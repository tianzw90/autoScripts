"""Issue 模块纯逻辑测试：项目过滤、版本构建、报告、Confluence 表格与配置。"""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from niuma.modules.issue.config import IssueConfigStore
from niuma.modules.issue.services.report import (
    build_confluence_table,
    build_version_from_milestone,
    filter_issue_projects,
    filter_project_paths,
    generate_single_version_report,
    milestone_fields,
    sanitize_filename,
)
from niuma.services.gitlab_client import IssueRecord


class FakeReportClient:
    def __init__(self) -> None:
        self.milestone_id = None

    def get_milestone_issues(self, _project, milestone_id):
        self.milestone_id = milestone_id
        return [
            {
                "project_id": 1,
                "iid": 2288,
                "title": "工作台增加履约基线功能",
                "web_url": "http://gitlab/2288",
                "state": "opened",
                "issue_type": "issue",
                "labels": ["proc_100%", "type_优化"],
                "milestone": {"title": "2026年12月14日版本"},
                "assignees": [{"name": "王军泳"}],
            },
            {
                "project_id": 1,
                "iid": 2289,
                "title": "已关闭问题",
                "web_url": "http://gitlab/2289",
                "state": "closed",
                "issue_type": "issue",
                "labels": [],
                "milestone": {"title": "2026年12月14日版本"},
                "assignees": [],
            },
        ]


class TestIssueServices(unittest.TestCase):
    def test_sanitize_filename(self) -> None:
        self.assertEqual(
            sanitize_filename("group/project 版本:1"), "group_project_版本_1"
        )
        self.assertEqual(sanitize_filename(""), "report")
        self.assertEqual(len(sanitize_filename("x" * 200)), 80)

    def test_filter_issue_projects(self) -> None:
        projects = [
            {"path_with_namespace": "group/i"},
            {"path_with_namespace": "group/app"},
            {"path_with_namespace": "i"},
            {"path_with_namespace": "supply-chain-fulfillment/i"},
            {"path_with_namespace": "group/i"},
        ]
        self.assertEqual(
            filter_issue_projects(projects),
            ["group/i", "i", "supply-chain-fulfillment/i"],
        )

    def test_filter_project_paths(self) -> None:
        paths = ["supply-chain-fulfillment/i", "SCF-Other/i"]
        self.assertEqual(
            filter_project_paths(paths, "supply"), ["supply-chain-fulfillment/i"]
        )
        self.assertEqual(filter_project_paths(paths, "scf"), ["SCF-Other/i"])
        self.assertEqual(len(filter_project_paths(paths, "")), 2)

    def test_milestone_fields(self) -> None:
        self.assertEqual(
            milestone_fields(
                {
                    "title": "2026年12月14日版本",
                    "state": "active",
                    "due_date": "2026-12-14T00:00:00Z",
                }
            ),
            ("2026-12-14", "进行中"),
        )
        self.assertEqual(
            milestone_fields({"title": "2026年12月10日版本", "state": "closed"}),
            ("2026-12-10", "已关闭"),
        )
        self.assertEqual(
            milestone_fields({"title": "无日期版本", "state": "other"}),
            ("—", "other"),
        )

    def test_generate_single_version_report(self) -> None:
        milestone = {
            "id": 74,
            "title": "2026年12月14日版本",
            "state": "active",
            "due_date": "2026-12-14T00:00:00Z",
            "web_url": "http://gitlab/milestones/74",
        }
        client = FakeReportClient()
        with tempfile.TemporaryDirectory() as tmp:
            version, path = generate_single_version_report(
                "supply-chain-fulfillment/i", milestone, Path(tmp), client
            )
            self.assertEqual(client.milestone_id, 74)
            self.assertEqual(len(version.issues), 2)
            self.assertTrue(path.exists())
            self.assertIn("supply-chain-fulfillment_i", path.name)
            text = path.read_text(encoding="utf-8")
            self.assertIn("# GitLab 版本 Issue 汇总", text)
            self.assertIn("| 2026年12月14日版本 | 2026-12-14 | 进行中 | 2 | 1 | 1 |", text)
            self.assertIn("[#2288](http://gitlab/2288)", text)

    def test_build_confluence_table(self) -> None:
        version = build_version_from_milestone(
            {
                "title": "2026年12月14日版本",
                "state": "active",
                "due_date": "2026-12-14T00:00:00Z",
            },
            {
                (1, 2288): IssueRecord(
                    project_id=1,
                    iid=2288,
                    title="标题 A",
                    web_url="http://gitlab/2288",
                    state="opened",
                    issue_type="issue",
                    labels=["a", "b"],
                    milestone="2026年12月14日版本",
                    assignees=["张三"],
                    sources={"里程碑"},
                )
            },
        )
        html, plain = build_confluence_table(version)
        for header in ("Issue", "标题", "状态", "里程碑", "负责人"):
            self.assertIn(f">{header}</th>", html)
        for removed in ("类型", "标签", "来源"):
            self.assertNotIn(f">{removed}</th>", html)
        self.assertIn(
            '<a href="http://gitlab/2288" style="color:#067BD3;'
            'text-decoration:none;">#2288</a>',
            html,
        )
        self.assertIn(
            "#2288\t标题 A\topened\t2026年12月14日版本\t张三", plain
        )

    def test_empty_confluence_table(self) -> None:
        version = build_version_from_milestone(
            {"id": 1, "title": "空版本", "state": "closed"}, {}
        )
        html, plain = build_confluence_table(version)
        self.assertIn('colspan="5"', html)
        self.assertIn("该版本没有关联 Issue。", plain)


class TestIssueConfig(unittest.TestCase):
    def test_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = IssueConfigStore(base_dir=Path(tmp))
            self.assertFalse(store.exists())
            self.assertEqual(store.data, {"gitlab_url": "", "token": "", "project": ""})

    def test_import_legacy_client_config(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            legacy = base / "client_config.json"
            legacy.write_text(
                json.dumps(
                    {
                        "gitlab_url": "http://gitlab",
                        "token": "secret",
                        "project": "group/i",
                    }
                ),
                encoding="utf-8",
            )
            store = IssueConfigStore(base_dir=base / "new")
            self.assertTrue(store.import_legacy(legacy))
            self.assertEqual(store.data["gitlab_url"], "http://gitlab")
            self.assertEqual(store.data["token"], "secret")
            self.assertEqual(store.data["project"], "group/i")

    def test_import_legacy_cli_projects(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            for index, first in enumerate(("plain/project", {"project": "dict/project"})):
                legacy = base / f"config{index}.json"
                legacy.write_text(
                    json.dumps({"gitlab_url": "u", "token": "t", "projects": [first]}),
                    encoding="utf-8",
                )
                store = IssueConfigStore(base_dir=base / f"new{index}")
                self.assertTrue(store.import_legacy(legacy))
                expected = first if isinstance(first, str) else first["project"]
                self.assertEqual(store.data["project"], expected)

    def test_invalid_legacy_is_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            legacy = base / "bad.json"
            legacy.write_text("not-json", encoding="utf-8")
            store = IssueConfigStore(base_dir=base / "new")
            self.assertFalse(store.import_legacy(legacy))
            self.assertEqual(store.data["project"], "")


if __name__ == "__main__":
    unittest.main()
