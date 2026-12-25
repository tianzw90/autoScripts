"""Confluence 模块纯逻辑测试：模板、页面树、配置迁移、Issue 映射、版本排序。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from niuma.modules.confluence.config import (
    DEFAULT_TITLE_TEMPLATE,
    ConfluenceConfigStore,
)
from niuma.modules.confluence.services.issues import build_issue_rows
from niuma.modules.confluence.services.release_template import (
    DEFAULT_RELEASE_SERVICES_EMPTY,
    DEFAULT_TEMPLATE_NAME,
    build_release_services_table,
    build_release_storage,
    render_release_template,
    upgrade_legacy_default_template,
)
from niuma.modules.confluence.services.template_html import (
    editor_html_to_storage,
    storage_to_editor_html,
)
from niuma.modules.confluence.tree import build_forest, index_pages
from niuma.services.gitlab_client import milestone_display_order


class TestReleaseTemplate(unittest.TestCase):
    def test_eight_sections_and_empty_issue_message(self) -> None:
        html = build_release_storage(
            issue_rows=[],
            issue_empty_message="未选择 GitLab 版本，Issue 表为空。",
        )
        self.assertEqual(html.count("<h2>"), 8)
        for title in (
            "一、上线内容",
            "二、发版服务",
            "三、表结构变动",
            "四、工作流配置",
            "五、光闸配置",
            "六、定时器配置",
            "七、系统参数变更",
            "八、变更 SQL",
        ):
            self.assertIn(f"<h2>{title}</h2>", html)
        self.assertIn("未选择 GitLab 版本，Issue 表为空。", html)
        self.assertIn("SCF_FRAME_ALLOC", html)
        self.assertIn("sql_script_flow", html)
        self.assertNotIn("2269", html)  # 不能写入内置示例数据

    def test_issue_row_link_and_empty_cells(self) -> None:
        row = (
            "123",
            "测试标题",
            "opened",
            "2026年12月14日版本",
            "张三, 李四",
            "http://gitlab.example/issues/123",
        )
        html = build_release_storage(issue_rows=[row])
        self.assertIn(
            '<a href="http://gitlab.example/issues/123">#123</a>', html
        )
        self.assertIn("测试标题", html)
        self.assertIn("张三, 李四", html)
        self.assertIn("&nbsp;", html)
        issue_section = html.split("<h2>二、发版服务</h2>")[0]
        for header in ("Issue", "标题", "状态", "里程碑", "负责人"):
            self.assertIn(f"<th>{header}</th>", issue_section)
        for removed in ("类型", "标签", "来源"):
            self.assertNotIn(f"<th>{removed}</th>", issue_section)

    def test_custom_template_placeholders(self) -> None:
        row = (
            "123",
            "测试标题",
            "opened",
            "M1",
            "张三",
            "http://gitlab.example/issues/123",
        )
        html = render_release_template(
            "<h1>{{title}}</h1><p>{{version}} / {{issue_count}}</p>{{issue_table}}",
            issue_rows=[row],
            version="M1",
            title="发布页",
        )
        self.assertIn("<h1>发布页</h1>", html)
        self.assertIn("<p>M1 / 1</p>", html)
        self.assertIn("#123", html)
        self.assertNotIn("{{issue_table}}", html)

    def test_issue_table_in_paragraph_is_unwrapped(self) -> None:
        row = (
            "123",
            "测试标题",
            "opened",
            "M1",
            "张三",
            "http://gitlab.example/issues/123",
        )
        html = render_release_template(
            "<p>{{issue_table}}</p>",
            issue_rows=[row],
        )
        self.assertTrue(html.startswith("<table>"))
        self.assertNotIn("<p><table>", html)

    def test_custom_sql_flow_url(self) -> None:
        html = render_release_template(
            '<a href="{{sql_flow_url}}">{{sql_flow_url}}</a>',
            sql_flow_url=(
                "http://gitlab.example.com/supply-chain-fulfillment/"
                "platform-dev-ops/sql_script_flow/tree/2026.12.10"
            ),
        )
        self.assertIn(
            "http://gitlab.example.com/supply-chain-fulfillment/"
            "platform-dev-ops/sql_script_flow/tree/2026.12.10",
            html,
        )

    def test_release_services_table_rendered_in_default_template(self) -> None:
        html = build_release_storage(
            issue_rows=[],
            release_services=[
                ("process", "feature", "无"),
                ("activiti", "master", "无"),
                ("前端", "feature", "无"),
            ],
        )
        self.assertNotIn("{{release_services}}", html)
        section = html.split("<h2>二、发版服务</h2>")[1].split(
            "<h2>三、表结构变动</h2>"
        )[0]
        for text in ("服务名称", "process", "activiti", "前端", "master"):
            self.assertIn(text, section)
        self.assertLess(section.find("process"), section.find("activiti"))
        self.assertLess(section.find("activiti"), section.find("前端"))

    def test_release_services_empty_message(self) -> None:
        html = build_release_storage(release_services=[])
        self.assertIn(DEFAULT_RELEASE_SERVICES_EMPTY, html)
        table = build_release_services_table([], "没有变更")
        self.assertIn("没有变更", table)
        self.assertNotIn("{{release_services}}", html)

    def test_release_services_placeholder_in_paragraph(self) -> None:
        html = render_release_template(
            "<p>{{release_services}}</p>",
            release_services=[("process", "feature", "无")],
        )
        self.assertTrue(html.startswith("<table>"))
        self.assertNotIn("<p><table>", html)

    def test_upgrade_legacy_default_template(self) -> None:
        legacy = (
            "<h2>一、上线内容</h2><p>{{issue_table}}</p>"
            "<h2>二、发版服务</h2><p>请按部署顺序依次执行。</p>"
            "<table><tr><th><p><strong>序号</strong></p></th>"
            "<th><p><strong>服务名称</strong></p></th>"
            "<th><p><strong>分支 / Tag</strong></p></th>"
            "<th><p><strong>备注（如 Nacos 配置变更）</strong></p></th></tr>"
            "<tr><td><p>无</p></td><td></td><td></td><td></td></tr></table>"
            "<h2>三、表结构变动</h2>"
            "<table><tr><th>数据库类型</th></tr></table>"
        )
        upgraded = upgrade_legacy_default_template(legacy)
        self.assertIn("{{release_services}}", upgraded)
        section_two = upgraded.split("<h2>二、发版服务</h2>")[1].split(
            "<h2>三、表结构变动</h2>"
        )[0]
        self.assertNotIn("<table", section_two)
        self.assertIn("数据库类型", upgraded)
        # 已升级 / 自定义表格不重复替换
        self.assertEqual(
            upgrade_legacy_default_template(upgraded), upgraded
        )
        custom = (
            "<h2>二、发版服务</h2><table><tr><th>服务名称</th></tr>"
            "<tr><td>手填</td></tr></table>"
        )
        self.assertIn("手填", custom)

    def test_config_store_upgrades_saved_default_template(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        legacy_template = (
            "<h2>二、发版服务</h2>"
            "<table><tr><th>服务名称</th><th>分支 / Tag</th></tr>"
            "<tr><td>无</td><td></td></tr></table>"
            "<h2>三、表结构变动</h2>"
        )
        (base / "confluence.json").write_text(
            json.dumps(
                {
                    "page_templates": {
                        DEFAULT_TEMPLATE_NAME: legacy_template,
                        "我的模板": legacy_template,
                    }
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        store = ConfluenceConfigStore(base_dir=base)
        templates = store.data["page_templates"]
        self.assertIn("{{release_services}}", templates[DEFAULT_TEMPLATE_NAME])
        # 自定义模板不动
        self.assertNotIn("{{release_services}}", templates["我的模板"])


class TestTemplateHtml(unittest.TestCase):
    QT_HTML = """<!DOCTYPE HTML><html><head><meta charset="utf-8" />
    <style type="text/css">p, li { white-space: pre-wrap; }</style></head>
    <body style=" font-family:'Sans Serif'; font-size:9pt;">
    <h2 style=" margin-top:16px;"><span style=" font-size:x-large; font-weight:700;">一、上线内容</span></h2>
    <p style=" margin-top:12px;">Hello <span style=" font-weight:700;">bold</span>
    <span style=" font-style:italic;">italic</span>
    <span style=" text-decoration: underline;">under</span></p>
    <ul><li>One</li><li>Two</li></ul>
    <table border="1"><tr><td><p align="center"><span style=" font-weight:700;">Issue</span></p></td>
    <td><p align="center"><span style=" font-weight:700;">标题</span></p></td></tr>
    <tr><td><p>#123</p></td><td><p>测试</p></td></tr></table>
    <pre><span style=" font-family:'monospace';">{&quot;a&quot;: 1}</span></pre>
    </body></html>"""

    def test_qt_html_is_cleaned_to_storage_format(self) -> None:
        cleaned = editor_html_to_storage(self.QT_HTML)
        self.assertNotIn("<style", cleaned)
        self.assertNotIn("font-weight", cleaned)
        self.assertIn("<h2>一、上线内容</h2>", cleaned)
        self.assertIn(
            "<p>Hello <strong>bold</strong>", cleaned
        )
        self.assertIn("<em>italic</em>", cleaned)
        self.assertIn("<u>under</u>", cleaned)
        self.assertIn("<ul><li>One</li><li>Two</li></ul>", cleaned)
        self.assertIn("<th>", cleaned)
        self.assertIn("</th>", cleaned)
        self.assertIn("<td>", cleaned)
        self.assertIn("<pre>{\"a\": 1}</pre>", cleaned)

    def test_editor_html_highlights_issue_placeholder(self) -> None:
        html = storage_to_editor_html(
            "<table><tr><td>{{issue_table}}</td></tr></table>"
        )
        self.assertIn('<table border="1"', html)
        self.assertIn("background-color:#FFF3C4", html)

    def test_issue_placeholder_is_unwrapped_from_paragraph(self) -> None:
        cleaned = editor_html_to_storage(
            '<html><body><p style="margin:0;">{{issue_table}}</p></body></html>'
        )
        self.assertEqual(cleaned, "{{issue_table}}")


class TestPageTree(unittest.TestCase):
    PAGES = [
        {"id": "1", "title": "B 目录", "ancestors": []},
        {"id": "2", "title": "A 目录", "ancestors": []},
        {"id": "3", "title": "B1 页面", "ancestors": [{"id": "1"}]},
        {"id": "4", "title": "A1 页面", "ancestors": [{"id": "1"}, {"id": "2"}]},
    ]

    def test_hierarchy_and_title_sorting(self) -> None:
        page_by_id, children, roots = index_pages(self.PAGES)
        self.assertEqual(set(page_by_id), {"1", "2", "3", "4"})
        self.assertEqual([p["id"] for p in sorted(roots, key=lambda p: p["title"])], ["2", "1"])
        forest = build_forest(self.PAGES)
        self.assertEqual([node.page["title"] for node in forest], ["A 目录", "B 目录"])
        self.assertEqual(
            [node.page["title"] for node in forest[0].children], ["A1 页面"]
        )

    def test_filter_keeps_hit_and_ancestors_only(self) -> None:
        forest = build_forest(self.PAGES, "a1")
        self.assertEqual([node.page["title"] for node in forest], ["A 目录", "B 目录"])
        # A1 的祖先 A(2) 和 B(1) 都保留；B1(3) 未命中，不保留
        self.assertEqual(
            [node.page["title"] for node in forest[0].children], ["A1 页面"]
        )
        self.assertEqual(forest[1].children, [])

    def test_empty_query_keeps_all(self) -> None:
        forest = build_forest(self.PAGES, "")
        self.assertEqual(len(forest), 2)


class TestConfluenceConfig(unittest.TestCase):
    def test_defaults_without_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = ConfluenceConfigStore(base_dir=Path(tmp))
            self.assertFalse(store.exists())
            self.assertEqual(store.data["auth_type"], "pat")
            self.assertEqual(store.data["timeout"], 30)
            self.assertEqual(
                store.data["page_title_template"], DEFAULT_TITLE_TEMPLATE
            )
            self.assertEqual(store.data["selected_template"], DEFAULT_TEMPLATE_NAME)
            self.assertIn(
                DEFAULT_TEMPLATE_NAME, store.data["page_templates"]
            )
            self.assertTrue(store.data["sql_flow_branch"])

    def test_import_legacy_overrides_defaults_and_keeps_unknown(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            legacy = base / "legacy.json"
            legacy.write_text(
                json.dumps(
                    {
                        "confluence_url": "https://conf.example",
                        "token": "secret",
                        "space_key": "SCF",
                        "custom_future_key": "keep-me",
                    }
                ),
                encoding="utf-8",
            )
            store = ConfluenceConfigStore(base_dir=base / "new")
            store.import_legacy(legacy)
            self.assertEqual(store.data["confluence_url"], "https://conf.example")
            self.assertEqual(store.data["token"], "secret")
            self.assertEqual(store.data["space_key"], "SCF")
            self.assertEqual(store.data["custom_future_key"], "keep-me")
            self.assertEqual(store.data["auth_type"], "pat")

    def test_save_and_reload(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            store = ConfluenceConfigStore(base_dir=base)
            store.data["gitlab_project"] = "group/project"
            store.save()
            reloaded = ConfluenceConfigStore(base_dir=base)
            self.assertEqual(reloaded.data["gitlab_project"], "group/project")


class TestIssueRows(unittest.TestCase):
    def test_dedup_sort_and_join(self) -> None:
        raw = [
            {
                "project_id": 1,
                "iid": 20,
                "title": "第二条",
                "web_url": "http://g/20",
                "state": "opened",
                "issue_type": "issue",
                "labels": ["b", "a"],
                "milestone": {"title": "M1"},
                "assignees": [{"name": "李四"}],
            },
            {
                "project_id": 1,
                "iid": 10,
                "title": "第一条",
                "web_url": "http://g/10",
                "state": "closed",
                "issue_type": "issue",
                "labels": [{"name": "x"}],
                "milestone": {"title": "M1"},
                "assignees": [{"username": "zhangsan"}],
            },
            {
                "project_id": 1,
                "iid": 20,
                "title": "第二条",
                "web_url": "http://g/20",
                "labels": ["c"],
            },
        ]
        rows = build_issue_rows(raw)
        self.assertEqual([row[0] for row in rows], ["10", "20"])
        self.assertEqual(rows[0][3], "M1")
        self.assertEqual(rows[0][4], "zhangsan")
        self.assertEqual(rows[1][4], "李四")
        self.assertEqual(rows[1][5], "http://g/20")
        self.assertEqual(len(rows[1]), 6)


class TestMilestoneOrder(unittest.TestCase):
    def test_newest_first_and_undated_last(self) -> None:
        milestones = [
            {"id": 1, "title": "2026年11月20日版本"},
            {"id": 2, "title": "2026年12月10日版本"},
            {"id": 3, "title": "无日期版本"},
        ]
        ordered = milestone_display_order(milestones)
        self.assertEqual([item["id"] for item in ordered], [2, 1, 3])


if __name__ == "__main__":
    unittest.main()
