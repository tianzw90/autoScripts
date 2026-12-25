"""知识库发版服务自动判定测试（假 GitLab，不访问网络）。"""

from __future__ import annotations

import unittest
from datetime import date, datetime, time, timedelta, timezone

from niuma.modules.confluence.services.release_services import (
    ReleaseService,
    classify_project,
    collect_release_services,
    resolve_version_window,
)


TZ = datetime.now().astimezone().tzinfo


def utc_iso(local_dt: datetime) -> str:
    return local_dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def local_noon(day: date) -> datetime:
    return datetime.combine(day, time(12, 0), tzinfo=TZ)


class FakeGitLab:
    def __init__(self, projects, branches, commits):
        self.projects = projects
        self.branches = branches
        self.commits = commits
        self.commit_calls = []

    def get_group_projects(self, _group):
        return list(self.projects)

    def get_branch(self, project, branch):
        names = self.branches.get(project, set())
        return {"name": branch} if branch in names else None

    def get_branch_commits(self, project, branch, since=None, until=None):
        self.commit_calls.append((project, branch, since, until))
        return list(self.commits.get((project, branch), []))


class TestReleaseServicesHelpers(unittest.TestCase):
    def test_classify_project(self) -> None:
        backend = classify_project(
            "supply-chain-fulfillment/platform-srv/platform-contract-srv"
        )
        assert backend is not None
        self.assertEqual((backend.kind, backend.name), ("backend", "contract"))
        process = classify_project(
            "supply-chain-fulfillment/platform-srv/platform-process-srv"
        )
        assert process is not None
        self.assertEqual((process.kind, process.name), ("backend", "process"))
        frontend = classify_project(
            "supply-chain-fulfillment/platform-web/supply-chain-fulfillment"
        )
        assert frontend is not None
        self.assertEqual((frontend.kind, frontend.name), ("frontend", "前端"))
        common = classify_project(
            "supply-chain-fulfillment/platform-common/platform-act-callback"
        )
        assert common is not None
        self.assertEqual((common.kind, common.name), ("activiti", "activiti"))
        self.assertIsNone(
            classify_project("supply-chain-fulfillment/docs/knowledge_base")
        )
        self.assertIsNone(classify_project("other/platform-srv/x"))

    def test_resolve_version_window(self) -> None:
        milestones = [
            {"title": "2026年12月15日版本"},
            {"title": "2026年12月10日版本"},
            {"title": "2026年11月26日版本"},
        ]
        prev_date, current_date = resolve_version_window(
            milestones, milestones[0]
        )
        self.assertEqual(prev_date, date(2026, 12, 10))
        self.assertEqual(current_date, date(2026, 12, 15))

        prev_date, current_date = resolve_version_window(
            milestones, None, "2026年12月15日版本"
        )
        self.assertEqual(prev_date, date(2026, 12, 10))
        self.assertEqual(current_date, date(2026, 12, 15))

        prev_date, current_date = resolve_version_window(
            milestones, {"title": "自定义版本"}
        )
        self.assertIsNone(prev_date)
        self.assertIsNone(current_date)


class TestCollectReleaseServices(unittest.TestCase):
    def setUp(self) -> None:
        self.since = date(2026, 12, 10)
        self.until = date(2026, 12, 15)
        p_contract = "supply-chain-fulfillment/platform-srv/platform-contract-srv"
        p_process = "supply-chain-fulfillment/platform-srv/platform-process-srv"
        p_capacity = "supply-chain-fulfillment/platform-srv/platform-capacity-srv"
        p_web = "supply-chain-fulfillment/platform-web/supply-chain-fulfillment"
        p_common = (
            "supply-chain-fulfillment/platform-common/platform-act-callback"
        )
        self.projects = [
            {
                "path_with_namespace": p_contract,
                "archived": False,
                "default_branch": "master",
            },
            {
                "path_with_namespace": p_process,
                "archived": False,
                "default_branch": "master",
            },
            {
                "path_with_namespace": p_capacity,
                "archived": False,
                "default_branch": "master",
            },
            {
                "path_with_namespace": p_web,
                "archived": False,
                "default_branch": "master",
            },
            {
                "path_with_namespace": p_common,
                "archived": False,
                "default_branch": "master",
            },
            {
                "path_with_namespace": "supply-chain-fulfillment/docs/knowledge_base",
                "archived": False,
                "default_branch": "master",
            },
        ]
        self.branches = {
            p_contract: {"feature"},
            p_process: {"feature"},
            p_capacity: {"feature"},
            p_web: {"feature"},
            p_common: {"master"},
        }
        # 窗口内：(2026-12-10, 2026-12-15]
        self.commits = {
            (p_contract, "feature"): [],
            (p_process, "feature"): [
                {
                    "committed_date": utc_iso(local_noon(date(2026, 12, 14))),
                    "title": "履约进度上报",
                },
                {
                    "committed_date": utc_iso(local_noon(date(2026, 12, 15))),
                    "title": "节点确认证明",
                },
            ],
            (p_capacity, "feature"): [
                # 上一版本当天（2026-12-10）不算本版本
                {
                    "committed_date": utc_iso(
                        datetime.combine(
                            date(2026, 12, 10), time(23, 59), tzinfo=TZ
                        )
                    ),
                    "title": "上一版本提交",
                }
            ],
            (p_web, "feature"): [
                {
                    "committed_date": utc_iso(local_noon(date(2026, 12, 14))),
                    "title": "工作台优化",
                },
                # 超出当前版本日期，过滤掉
                {
                    "committed_date": utc_iso(local_noon(date(2026, 12, 16))),
                    "title": "下一版本提交",
                },
            ],
            (p_common, "master"): [
                {
                    "committed_date": utc_iso(local_noon(date(2026, 12, 12))),
                    "title": "工作流回调调整",
                }
            ],
        }
        self.client = FakeGitLab(self.projects, self.branches, self.commits)

    def test_collect_changed_services_in_order(self) -> None:
        notes = []
        services = collect_release_services(
            self.client,
            since_date=self.since,
            until_date=self.until,
            log_fn=notes.append,
        )
        self.assertEqual(
            [(s.name, s.branch, s.kind) for s in services],
            [
                ("process", "feature", "backend"),
                ("activiti", "master", "activiti"),
                ("前端", "feature", "frontend"),
            ],
        )
        process = services[0]
        self.assertEqual(process.commit_count, 2)
        self.assertEqual(process.latest_commit_date, "2026-12-15")
        self.assertEqual(process.latest_commit_title, "节点确认证明")
        self.assertEqual(process.table_row(), ("process", "feature", "无"))

        # 传参时带上了时间范围
        for _project, _branch, since, until in self.client.commit_calls:
            self.assertTrue(since and until)
        self.assertTrue(any("process" in note for note in notes))

    def test_missing_dates_or_branch(self) -> None:
        self.assertEqual(
            collect_release_services(self.client, since_date=None, until_date=None),
            [],
        )
        self.assertEqual(
            collect_release_services(
                self.client,
                since_date=date(2026, 12, 15),
                until_date=date(2026, 12, 10),
            ),
            [],
        )


class TestReleaseServiceRow(unittest.TestCase):
    def test_table_row(self) -> None:
        service = ReleaseService(name="process", branch="feature", kind="backend", project="p")
        self.assertEqual(service.table_row(), ("process", "feature", "无"))


if __name__ == "__main__":
    unittest.main()
