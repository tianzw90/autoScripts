"""Issue 模块异步链路测试（假 GitLab，不访问网络）。"""

from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEventLoop, QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from niuma.modules.issue.config import IssueConfigStore  # noqa: E402
from niuma.modules.issue.module import IssueModule  # noqa: E402


PROJECTS = [
    {"path_with_namespace": "supply-chain-fulfillment/i"},
    {"path_with_namespace": "other/app"},
    {"path_with_namespace": "SCF-Other/i"},
]

MILESTONES = [
    {
        "id": 1,
        "title": "2026年12月14日版本",
        "state": "active",
        "due_date": "2026-12-14T00:00:00Z",
        "web_url": "http://gitlab/milestones/1",
    },
    {
        "id": 2,
        "title": "2026年12月10日版本",
        "state": "closed",
        "due_date": "2026-12-10T00:00:00Z",
        "web_url": "http://gitlab/milestones/2",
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


class FakeGitLabClient:
    def find_projects(self, _query=""):
        return list(PROJECTS)

    def get_milestones(self, _project):
        return list(MILESTONES)

    def get_milestone_issues(self, _project, milestone_id):
        return list(ISSUES) if int(milestone_id) == 1 else []

    def get_current_user(self):
        return {"name": "张三", "username": "zhangsan"}


def wait_until(predicate, timeout_ms: int = 4000) -> bool:
    deadline = time.monotonic() + timeout_ms / 1000
    loop = QEventLoop()

    def tick() -> None:
        if predicate() or time.monotonic() >= deadline:
            loop.quit()
        else:
            QTimer.singleShot(20, tick)

    tick()
    loop.exec()
    return predicate()


class TestIssueAsyncFlow(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        store = IssueConfigStore(base_dir=base)
        store.data.update(
            {
                "gitlab_url": "http://gitlab.example",
                "token": "token",
                "project": "supply-chain-fulfillment/i",
            }
        )
        self.errors = []
        self.module = IssueModule(
            lambda _level, _message: None, config_store=store
        )
        self.module._client = lambda: FakeGitLabClient()
        self.module._output_dir = lambda: base / "output"
        self.module._handle_error = lambda exc: self.errors.append(exc)

    def tearDown(self) -> None:
        self.module.deleteLater()
        self.app.processEvents()
        self.tmp.cleanup()

    def test_load_projects_versions_and_report(self) -> None:
        self.module._load_projects()
        self.assertTrue(
            wait_until(lambda: len(self.module._all_projects) > 0),
            f"errors={self.errors}",
        )
        self.assertEqual(
            self.module._all_projects,
            ["SCF-Other/i", "supply-chain-fulfillment/i"],
        )
        self.assertEqual(self.module.popup.count(), 2)

        self.module._load_milestones()
        self.assertTrue(
            wait_until(lambda: self.module._selected_milestone is not None),
            f"errors={self.errors}",
        )
        self.assertEqual(self.module.tbl_versions.rowCount(), 2)
        self.assertEqual(
            self.module._selected_milestone["title"], "2026年12月14日版本"
        )
        self.assertIn("进行中", self.module.lbl_version_info.text())
        self.assertTrue(self.module.btn_generate.isEnabled())

        self.module._generate_report()
        self.assertTrue(
            wait_until(lambda: self.module._last_version is not None),
            f"errors={self.errors}",
        )
        self.assertIsNotNone(self.module._last_report)
        assert self.module._last_report is not None
        self.assertTrue(self.module._last_report.exists())
        self.assertEqual(self.module.tbl_issues.rowCount(), 1)
        self.assertEqual(self.module.tbl_issues.item(0, 0).text(), "#2288")
        self.assertEqual(
            self.module.tbl_issues.item(0, 3).text(), "2026年12月14日版本"
        )
        self.assertEqual(self.module.tbl_issues.item(0, 4).text(), "王军泳")
        self.assertIn("Issue：1", self.module.lbl_version_info.text())
        self.assertTrue(self.module.btn_copy.isEnabled())
        self.assertTrue(self.module.btn_open_report.isEnabled())
        self.assertEqual(self.errors, [])


if __name__ == "__main__":
    unittest.main()
