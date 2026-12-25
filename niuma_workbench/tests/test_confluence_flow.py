"""Confluence 模块异步链路测试（假服务，不访问网络）。"""

from __future__ import annotations

import os
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEventLoop, QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox  # noqa: E402

from niuma.modules.confluence.config import ConfluenceConfigStore  # noqa: E402
from niuma.modules.confluence.module import ConfluenceModule  # noqa: E402


PAGES = [
    {"id": "101", "title": "发布目录", "ancestors": []},
    {"id": "102", "title": "历史版本", "ancestors": []},
    {"id": "103", "title": "2026.12 发布", "ancestors": [{"id": "101"}]},
    {"id": "104", "title": "2026.11 发布", "ancestors": [{"id": "101"}]},
]

MILESTONES = [
    {
        "id": 1,
        "title": "2026年12月14日版本",
        "state": "active",
        "due_date": "2026-12-14T00:00:00Z",
    },
    {
        "id": 2,
        "title": "2026年12月10日版本",
        "state": "closed",
        "due_date": "2026-12-10T00:00:00Z",
    },
]

ISSUES = [
    {
        "project_id": 1,
        "iid": 2288,
        "title": "工作台增加履约基线功能",
        "web_url": "http://gitlab/2288",
        "state": "opened",
        "issue_type": "issue",
        "labels": ["proc_100%"],
        "milestone": {"title": "2026年12月14日版本"},
        "assignees": [{"name": "王军泳"}],
    }
]


class FakeConfluenceClient:
    def __init__(self) -> None:
        self.created = []

    def get_spaces(self):
        return [
            {"key": "UAA", "name": "平台 UAA"},
            {"key": "SCF", "name": "供应链履约"},
        ]

    def get_pages(self, _space_key):
        return list(PAGES)

    def find_page_by_title(self, _space_key, _title):
        return None

    def create_page(self, space_key, title, storage, parent_id=""):
        page = {
            "id": "201",
            "title": title,
            "_links": {"webui": "/pages/201"},
        }
        self.created.append((space_key, title, storage, parent_id))
        return page

    def page_url(self, page):
        return f"https://conf.example.com/pages/{page.get('id')}"


class FakeGitLabClient:
    def get_milestones(self, _project):
        return list(MILESTONES)

    def get_milestone_issues(self, _project, milestone_id):
        return list(ISSUES) if int(milestone_id) == 1 else []

    def get_branches(self, _project):
        return [
            {"name": "master", "default": True},
            {"name": "2026.12.03", "default": False},
        ]

    def get_group_projects(self, _group):
        return [
            {
                "path_with_namespace": (
                    "supply-chain-fulfillment/platform-srv/"
                    "platform-process-srv"
                ),
                "archived": False,
                "default_branch": "master",
            }
        ]

    def get_branch(self, _project, branch):
        return {"name": branch} if branch == "feature" else None

    def get_branch_commits(self, _project, _branch, since=None, until=None):
        local_tz = datetime.now().astimezone().tzinfo
        dt = datetime(2026, 12, 12, 12, 0, tzinfo=local_tz).astimezone(
            timezone.utc
        )
        return [
            {
                "committed_date": dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "title": "节点确认证明",
            }
        ]


class FakeTemplateDialog:
    action_value = "save_as"
    new_name = "新模板"
    new_content = "<p>{{issue_table}}</p>"

    def __init__(self, _name, _content, _existing, parent=None):
        self.parent = parent

    def exec(self):
        return QDialog.DialogCode.Accepted

    def action(self):
        return self.action_value

    def template_name(self):
        return self.new_name

    def template_content(self):
        return self.new_content


def wait_until(predicate, timeout_ms: int = 4000) -> bool:
    deadline = time.monotonic() + timeout_ms / 1000
    loop = QEventLoop()

    def tick() -> None:
        if predicate() or time.monotonic() >= deadline:
            # 用 singleShot(0) 而不是直接 quit：tick() 可能在 loop.exec()
            # 之前就被调用，直接 quit 会被丢掉，导致事件循环永远不退出。
            QTimer.singleShot(0, loop.quit)
        else:
            QTimer.singleShot(20, tick)

    tick()
    loop.exec()
    return predicate()


class TestConfluenceAsyncFlow(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        store = ConfluenceConfigStore(base_dir=Path(self.tmp.name))
        store.data.update(
            {
                "space_key": "SCF",
                "parent_page_id": "101",
                "page_title_template": "版本发布 - {version}",
            }
        )
        self.errors = []
        self.module = ConfluenceModule(
            lambda _level, _message: None, config_store=store
        )
        self.module._client = lambda: FakeConfluenceClient()
        self.module._gitlab_client = lambda: FakeGitLabClient()
        self.module._handle_error = lambda exc: self.errors.append(exc)
        self.module.ed_url.setText("https://conf.example.com")
        self.module.ed_token.setText("token")
        self.module.ed_gitlab_url.setText("https://gitlab.example.com")
        self.module.ed_gitlab_token.setText("token")
        self.module.ed_gitlab_project.setText("group/project")

    def tearDown(self) -> None:
        self.module.deleteLater()
        self.app.processEvents()
        self.tmp.cleanup()

    def test_full_auto_chain(self) -> None:
        self.module._load_spaces()
        ready = wait_until(lambda: self.module._issue_state == "ready")
        self.assertTrue(ready, f"errors={self.errors}")

        self.assertEqual(self.module.cb_space.count(), 2)
        self.assertEqual(self.module._current_space_key(), "SCF")
        self.assertEqual(self.module.tree_pages.topLevelItemCount(), 2)
        self.assertEqual(
            self.module._selected_parent["id"], "101"
        )
        self.assertEqual(self.module.cb_version.count(), 2)
        self.assertEqual(
            self.module._selected_milestone["id"], 1
        )
        self.assertEqual(self.module._issue_state, "ready")
        self.assertEqual(len(self.module._issue_rows), 1)
        self.assertEqual(self.module._issue_rows[0][0], "2288")
        self.assertEqual(self.module._issue_rows[0][4], "王军泳")
        self.assertGreaterEqual(self.module.cb_template.count(), 1)
        self.assertTrue(self.module._current_template_name())
        self.assertTrue(
            wait_until(lambda: self.module.cb_sql_branch.count() > 0),
            f"errors={self.errors}",
        )
        self.assertEqual(self.module._sql_flow_branch(), "2026.12.03")
        self.assertEqual(
            self.module._sql_flow_url(),
            "https://gitlab.example.com/supply-chain-fulfillment/"
            "platform-dev-ops/sql_script_flow/tree/2026.12.03",
        )
        self.assertTrue(self.module.btn_create.isEnabled())
        self.assertEqual(self.errors, [])

    def test_save_as_keeps_original_template(self) -> None:
        original = self.module._current_template_name()
        original_content = self.module._current_template_content()
        FakeTemplateDialog.action_value = "save_as"
        with patch(
            "niuma.modules.confluence.module.TemplateEditorDialog",
            FakeTemplateDialog,
        ):
            self.module._open_template_dialog(original, original_content)

        self.assertIn(original, self.module._templates)
        self.assertEqual(
            self.module._templates[FakeTemplateDialog.new_name],
            FakeTemplateDialog.new_content,
        )
        self.assertEqual(
            self.module._current_template_name(), FakeTemplateDialog.new_name
        )

    def test_create_page_fills_release_services(self) -> None:
        conf_client = FakeConfluenceClient()
        self.module._client = lambda: conf_client
        self.module._load_spaces()
        self.assertTrue(
            wait_until(
                lambda: self.module._issue_state == "ready"
                and self.module.btn_create.isEnabled()
            ),
            f"errors={self.errors}",
        )

        asked = []

        def fake_question(_parent, _title, text, *_args, **_kwargs):
            asked.append(text)
            return QMessageBox.StandardButton.Yes

        with (
            patch(
                "niuma.modules.confluence.module.QMessageBox.question",
                side_effect=fake_question,
            ),
            patch(
                "niuma.modules.confluence.module.QMessageBox.information"
            ),
            patch(
                "niuma.modules.confluence.module.QDesktopServices.openUrl"
            ),
        ):
            self.module._create_page()
            self.assertTrue(
                wait_until(lambda: len(conf_client.created) == 1),
                f"errors={self.errors}",
            )

        self.assertTrue(asked)
        self.assertIn("发版服务：process", asked[-1])
        storage = conf_client.created[0][2]
        self.assertNotIn("{{release_services}}", storage)
        self.assertIn("process", storage)
        self.assertIn("feature", storage)
        self.assertEqual(self.errors, [])


if __name__ == "__main__":
    unittest.main()
