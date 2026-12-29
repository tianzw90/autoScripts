"""提示词工坊界面层测试（offscreen）：导航、转译向导、词典、仓库扫描、规则工坊、任务装配、设置。"""

from __future__ import annotations

import json
import os
import socket
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QDialog, QMessageBox  # noqa: E402

from niuma.modules.forge.engine import BizEngine  # noqa: E402
from niuma.modules.forge.module import BIZ_PAGES, DEV_PAGES, ForgeModule  # noqa: E402
from niuma.modules.forge.store import ForgeStore  # noqa: E402
from niuma.modules.forge.views.biz_workshop import BizWorkshopPage  # noqa: E402
from niuma.modules.forge.views.doctor_dialog import DoctorDialog, RuleFixDialog  # noqa: E402
from niuma.modules.forge.views.glossary_dialog import (  # noqa: E402
    GlossaryEditDialog,
    GlossaryExportDialog,
    GlossaryImportDialog,
)
from niuma.modules.forge.views.project_hub import ProjectHubPage  # noqa: E402
from niuma.modules.forge.views.rule_dialogs import LessonDialog, RuleEditDialog, RuleTransferDialog  # noqa: E402
from niuma.modules.forge.views.rule_studio import RuleStudioPage  # noqa: E402
from niuma.modules.forge.views.scan_dialog import ProjectScanDialog  # noqa: E402
from niuma.modules.forge.views.settings import SettingsPage  # noqa: E402
from niuma.modules.forge.views.task_assembler import TaskAssemblerPage  # noqa: E402


def _free_port() -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


class _UiGateway:
    """可编排的假模型网关。"""

    def __init__(self) -> None:
        self.json_responses = []
        self.stream_response = "## 1. 任务目标与业务边界\n研发提示词正文"
        self.test_result = {"ok": True, "latencyMs": 12, "message": "连接成功", "replySnippet": "pong"}
        self.calls = []

    def chat_json(self, *, system, user, parser, role="strong", temperature=None, max_tokens=None, profile=None):
        self.calls.append(("chat_json", role, system, user))
        return parser(self.json_responses.pop(0))

    def chat_completion_stream(self, messages, **kwargs):
        self.calls.append(("stream", messages))
        return self.stream_response

    def test_model(self, profile):
        return dict(self.test_result)


def clarify_payload():
    return {
        "detectedTerms": [{"rawPhrase": "科室", "matchedTerm": "部门", "note": "组织单元"}],
        "missingRisks": ["导出范围未明确"],
        "questions": [
            {
                "id": "q1",
                "category": "范围边界",
                "question": "导出哪些数据？",
                "multiSelect": False,
                "options": [{"key": "A", "label": "当前筛选条件"}, {"key": "B", "label": "全部数据"}],
                "defaultSuggestion": "A",
            },
            {
                "id": "q2",
                "category": "交互",
                "question": "点击后如何反馈？",
                "multiSelect": False,
                "options": [{"key": "A", "label": "无反馈"}, {"key": "B", "label": "弹窗提示并置灰按钮"}],
                "defaultSuggestion": "B",
            },
        ],
    }


def compiler_payload():
    return {
        "title": "订单列表按筛选导出",
        "bizChecklistMd": "| 项 | 结论 |\n| --- | --- |\n| 导出范围 | 当前筛选条件 |",
        "bizPromptMd": "## 专业提示词\n请实现订单列表按筛选条件导出。",
        "deltaSpec": {
            "summary": "列表页新增按当前筛选条件导出",
            "targetModules": ["订单列表页"],
            "scopeAndFilters": ["按当前筛选条件导出（AND 关系）"],
            "functionalChanges": [
                {
                    "item": "导出按钮",
                    "trigger": "点击导出按钮",
                    "behavior": "导出当前筛选条件下的记录",
                    "stateConstraints": "仅已审核状态可导出",
                    "exceptionAndIdempotency": "重复点击防抖 3 秒",
                }
            ],
            "dataWriteback": [],
            "explicitNonGoals": ["不改变列表查询逻辑"],
            "glossaryMappings": [{"bizTerm": "部门", "codeMapping": "sys_dept.dept_id"}],
            "acceptanceCriteria": ["导出文件包含当前筛选条件下的全部记录"],
        },
    }


def lesson_payload():
    return {
        "ruleKey": "dm-no-group-concat",
        "title": "达梦禁用 GROUP_CONCAT",
        "category": "db",
        "scopeGlobs": ["**/sql/**"],
        "severity": "must",
        "enforcement": "hook",
        "antiPattern": "使用 GROUP_CONCAT",
        "preferredPattern": "使用 LISTAGG",
        "hookPattern": "GROUP_CONCAT",
    }


def _java_file(lines: int) -> str:
    body = ["package com.example.demo.service;", "public class DemoService {"]
    for i in range(lines - 3):
        body.append(f"  // 业务处理步骤 {i}，保证文件具备足够行数用于抽样")
    body.append("}")
    return "\n".join(body)


class TestForgeModuleUi(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.db_path = self.base / "forge.db"
        self.port = _free_port()
        seed = ForgeStore(self.db_path)
        seed.save_settings(
            {"mcp": {"port": self.port}, "shortcut": {"enabled": False, "accelerator": "Alt+Shift+P"}}
        )
        seed.close()
        self.logs = []
        self.module = ForgeModule(lambda level, msg: self.logs.append((level, msg)), db_path=str(self.db_path))
        self.gateway = _UiGateway()
        self.module.gateway = self.gateway
        self.module.engine = BizEngine(self.module.store, self.gateway)

    def tearDown(self) -> None:
        self.module.on_close()
        self.module.deleteLater()
        self.app.processEvents()
        self.tmp.cleanup()

    def _wait(self, predicate, timeout: float = 6.0) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            self.app.processEvents()
            if predicate():
                return True
            time.sleep(0.01)
        self.app.processEvents()
        return bool(predicate())

    def _make_repo(self) -> Path:
        repo = self.base / "demo-repo"
        repo.mkdir(parents=True, exist_ok=True)
        (repo / "pom.xml").write_text(
            "<project><dependencies>"
            "<dependency><artifactId>spring-boot-starter-web</artifactId></dependency>"
            "<dependency><artifactId>mybatis-plus-boot-starter</artifactId></dependency>"
            "<dependency><artifactId>DmJdbcDriver18</artifactId></dependency>"
            "</dependencies></project>",
            encoding="utf-8",
        )
        src = repo / "src" / "main" / "java" / "com" / "example"
        src.mkdir(parents=True, exist_ok=True)
        (src / "Main.java").write_text(_java_file(80), encoding="utf-8")
        return repo

    def _prepare_project_and_spec(self):
        repo = self._make_repo()
        project = self.module.store.save_project({"name": "Demo 项目", "rootPath": str(repo)})
        self.module.refresh_projects()
        self.module.set_current_project(project["id"])
        self.gateway.json_responses = [clarify_payload(), compiler_payload()]
        clarified = self.module.engine.clarify(None, "feature_mod", "列表页加个导出按钮，要按部门过滤")
        self.module.engine.compile_spec(clarified["specId"], {"q1": ["A"], "q2": ["B"]}, {})
        spec = self.module.engine.confirm_spec(clarified["specId"])
        return repo, project, spec

    # ------------------------------------------------------------------
    def test_navigation_modes_and_pages(self) -> None:
        m = self.module
        self.assertTrue(m.mcp_status["running"])
        self.assertEqual(m.current_mode(), "biz")
        self.assertEqual(m.current_page_key(), "biz_workshop")
        self.assertEqual([b.text() for b in m._nav_buttons], [label for _k, label in BIZ_PAGES])
        self.assertIsInstance(m.stack.currentWidget(), BizWorkshopPage)

        m.set_mode("dev")
        self.assertEqual(m.current_mode(), "dev")
        self.assertEqual(m.current_page_key(), "project_hub")
        self.assertEqual([b.text() for b in m._nav_buttons], [label for _k, label in DEV_PAGES])
        self.assertIsInstance(m.stack.currentWidget(), ProjectHubPage)

        m.show_page("task_assembler")
        self.assertIsInstance(m.stack.currentWidget(), TaskAssemblerPage)
        m.show_page("glossary")
        self.assertEqual(m.current_mode(), "dev")
        self.assertEqual(m.current_page_key(), "glossary")

        # 跨模式跳转自动切换模式
        m.show_page("biz_workshop")
        self.assertEqual(m.current_mode(), "biz")
        self.assertIsInstance(m.stack.currentWidget(), BizWorkshopPage)
        m.show_page("rule_studio")
        self.assertEqual(m.current_mode(), "dev")
        self.assertIsInstance(m.stack.currentWidget(), RuleStudioPage)
        m.show_page("settings")
        self.assertIsInstance(m.stack.currentWidget(), SettingsPage)
        # 设置页 on_show 同步到真实设置
        self.assertEqual(m.page("settings").sp_mcp_port.value(), self.port)

        m.activate_biz_workshop(True)
        self.assertEqual(m.current_mode(), "biz")
        self.assertEqual(m.current_page_key(), "biz_workshop")
        self.assertTrue(any("已唤起业务转译" in msg for _lvl, msg in self.logs))

        # 模式切换会持久化
        m.set_mode("dev")
        self.assertEqual(m.store.get_settings()["ui"]["mode"], "dev")

    def test_biz_workshop_wizard_flow(self) -> None:
        m = self.module
        page = m.page("biz_workshop")
        self.assertEqual(page.lbl_scope.text(), "当前词典范围：未关联项目（仅挂载全局业务词典）")

        # 过短输入应给出提示且不调用模型
        with mock.patch("niuma.modules.forge.views.biz_workshop.QMessageBox.warning") as warn:
            page.ed_raw.setPlainText("短")
            page._start_clarify()
            warn.assert_called_once()
        self.assertEqual(page._step, 0)

        page.ed_raw.setPlainText("列表页加个导出按钮，要按部门过滤")
        self.gateway.json_responses = [clarify_payload(), compiler_payload()]
        with mock.patch("niuma.modules.forge.views.biz_workshop.QMessageBox.warning") as warn:
            page._start_clarify()
            self.assertTrue(self._wait(lambda: page._step == 1))
            warn.assert_not_called()
        self.assertEqual(len(page._question_cards), 2)
        self.assertEqual(page.lbl_progress.text(), "请确认以下边界（已处理 0 / 2）")
        self.assertFalse(page._insight_card.isHidden())

        # 未回答时编译应被拦截
        with mock.patch("niuma.modules.forge.views.biz_workshop.QMessageBox.warning") as warn:
            page._compile_spec()
            warn.assert_called_once()
            self.assertIn("还有 2 道题未选择", warn.call_args[0][2])
        self.assertEqual(page._step, 1)

        # 一键应用推荐默认项
        page._apply_defaults()
        self.assertEqual(page._question_cards[0].picked(), ["A"])
        self.assertEqual(page._question_cards[1].picked(), ["B"])
        self.assertEqual(page.lbl_progress.text(), "请确认以下边界（已处理 2 / 2）")

        # 待定切换
        card0 = page._question_cards[0]
        card0.btn_undecided.setChecked(True)
        self.assertEqual(card0.picked(), [])
        self.assertTrue(card0.body.isHidden())
        card0.btn_undecided.setChecked(False)
        self.assertFalse(card0.body.isHidden())
        # 取消待定后需重新作答，否则仍计为未回答
        self.assertTrue(card0.apply_default())
        self.assertEqual(card0.picked(), ["A"])

        page._compile_spec()
        self.assertTrue(self._wait(lambda: page._step == 2))
        self.assertEqual(page.lbl_review_title.text(), "订单列表按筛选导出")
        self.assertIn("导出范围", page.view_checklist.toPlainText())
        self.assertIn("列表页加个导出按钮", page.view_raw.toPlainText())
        delta_text = page.view_delta.toPlainText()
        self.assertIn("变更目标", delta_text)
        self.assertIn("订单列表页", delta_text)
        self.assertIn("验收标准", delta_text)
        self.assertIn("专业提示词", page.view_prompt.toPlainText())

        page._confirm_spec()
        self.assertTrue(self._wait(lambda: page._step == 3))
        spec = page._spec
        self.assertEqual(spec["status"], "confirmed")
        self.assertTrue(spec["specNo"].startswith("REQ-"))
        self.assertEqual(page.lbl_done_specno.text(), spec["specNo"])

        page._export_token()
        self.assertFalse(page.card_token.isHidden())
        token = page.ed_token.toPlainText()
        self.assertTrue(token.startswith("CFSPEC1:"))
        page._copy_token()
        self.assertEqual(QApplication.clipboard().text(), token)

        filename, text = m.engine.export_transfer_file(spec["id"])
        self.assertEqual(filename, f"{spec['specNo']}.cfspec.json")
        self.assertIn('"format": "cfspec"', text)

        page.reset_all()
        self.assertEqual(page._step, 0)
        self.assertEqual(page.ed_raw.toPlainText(), "")
        self.assertTrue(page.card_token.isHidden())

    def test_biz_workshop_undecided_answers(self) -> None:
        page = self.module.page("biz_workshop")
        page.ed_raw.setPlainText("列表页加个导出按钮，要按部门过滤")
        self.gateway.json_responses = [clarify_payload(), compiler_payload()]
        page._start_clarify()
        self.assertTrue(self._wait(lambda: page._step == 1))
        for card in page._question_cards:
            card.btn_undecided.setChecked(True)
        self.assertEqual(page.lbl_progress.text(), "请确认以下边界（已处理 2 / 2）")
        page._compile_spec()
        self.assertTrue(self._wait(lambda: page._step == 2))
        spec = page._spec
        self.assertEqual(
            spec["clarifyAnswers"],
            {"q1": ["待定（业务方暂未确定）"], "q2": ["待定（业务方暂未确定）"]},
        )

    def test_glossary_page_and_dialogs(self) -> None:
        m = self.module
        page = m.page("glossary")
        m.show_page("glossary")
        self.assertEqual(page.table.rowCount(), 0)
        self.assertFalse(page.lbl_empty.isHidden())

        dlg = GlossaryEditDialog(page, m, None)
        dlg.ed_term.setText("部门")
        dlg.ed_aliases.setText("组织，科室")
        dlg.ed_definition.setPlainText("行政组织单元")
        dlg.ed_mapping.setText("sys_dept.dept_id")
        dlg._save()
        self.assertEqual(dlg.result(), QDialog.DialogCode.Accepted)
        page.reload()
        self.assertEqual(page.table.rowCount(), 1)
        self.assertEqual(page.table.item(0, 0).text(), "部门\n别名：组织、科室")
        self.assertEqual(page.table.item(0, 2).text(), "sys_dept.dept_id")
        self.assertEqual(page.table.item(0, 4).text(), "全局")

        # 空术语被拒绝
        bad = GlossaryEditDialog(page, m, None)
        with mock.patch("niuma.modules.forge.views.glossary_dialog.QMessageBox.warning") as warn:
            bad._save()
            warn.assert_called_once()

        # 编辑已有词条
        entry = m.store.list_glossary()[0]
        edit = GlossaryEditDialog(page, m, entry)
        edit.ed_definition.setPlainText("更新后的口径")
        edit._save()
        self.assertEqual(m.store.get_glossary(entry["id"])["definition"], "更新后的口径")

        # 导入
        imp = GlossaryImportDialog(page, m)
        imp.ed_text.setPlainText(
            json.dumps([{"bizTerm": "部门"}, {"bizTerm": "工单", "definition": "业务单据", "aliases": ["单据"]}])
        )
        imp._import()
        self.assertEqual(imp.result(), QDialog.DialogCode.Accepted)
        page.reload()
        self.assertEqual(page.table.rowCount(), 2)
        self.assertTrue(any("新增 1 条，跳过重复 1 条" in msg for _lvl, msg in self.logs))

        exp = GlossaryExportDialog(page, m, m.store.export_glossary_text())
        self.assertIn("工单", exp.ed_text.toPlainText())
        exp._copy()
        self.assertIn("工单", QApplication.clipboard().text())

        # 作用域筛选
        with mock.patch("niuma.modules.forge.views.glossary.GlossaryExportDialog.exec", return_value=0):
            page.cb_scope.setCurrentIndex(page.cb_scope.findData("global"))
        self.assertEqual(page.table.rowCount(), 2)
        page.cb_scope.setCurrentIndex(page.cb_scope.findData("all"))
        self.assertEqual(page.table.rowCount(), 2)

    def test_project_scan_hub_and_rule_studio(self) -> None:
        m = self.module
        repo = self._make_repo()
        hub = m.page("project_hub")
        m.show_page("project_hub")
        dlg = ProjectScanDialog(hub, m, None)
        dlg.ed_root.setText(str(repo))
        dlg._run_scan()
        self.assertTrue(self._wait(lambda: dlg.report is not None))
        self.assertEqual(dlg.stack.currentIndex(), 1)
        self.assertEqual(dlg.ed_name.text(), "demo-repo")
        self.assertEqual(dlg.ed_code.text(), "demo-repo")
        self.assertGreaterEqual(len(dlg._draft_items), 2)
        self.assertTrue(all(i["checkbox"].isChecked() for i in dlg._draft_items))
        self.assertGreaterEqual(len(dlg._verify_rows), 1)

        # 增删验证命令行
        dlg._add_verify_row("自定义", "echo ok", "all")
        self.assertEqual(len(dlg._verify_rows), 3)
        dlg._remove_verify_row(dlg._verify_rows[-1])
        self.assertEqual(len(dlg._verify_rows), 2)

        dlg._save()
        self.assertTrue(self._wait(lambda: dlg.result_project is not None))
        project = dlg.result_project
        m.refresh_projects()
        m.set_current_project(project["id"])
        self.assertEqual(m.current_project()["name"], "demo-repo")
        self.assertEqual(m.cb_project.currentText(), "demo-repo")
        rules = m.store.list_rules(project["id"])
        self.assertEqual(len(rules), len(dlg._draft_items))
        self.assertTrue(any("已保存项目「demo-repo」" in msg for _lvl, msg in self.logs))

        # 规则工坊
        m.show_page("rule_studio")
        studio = m.page("rule_studio")
        self.assertEqual(studio.stack.currentIndex(), 1)
        self.assertGreater(len(studio._rules), 0)
        self.assertIsNotNone(studio._preview)
        paths = [f["relativePath"] for f in studio._preview["files"]]
        self.assertIn("AGENTS.md", paths)
        self.assertIn("CLAUDE.md", paths)
        self.assertIn(".cursor/rules/workflow.mdc", paths)
        self.assertNotIn(".contextforge/hooks/pretooluse-guard.mjs", paths)
        self.assertTrue(studio.btn_write.isEnabled())

        # 勾选 hooks 但暂无 hook 规则时给出告警并跳过 Hooks 产物
        studio._target_checks["hooks"].setChecked(True)
        self.assertTrue(any("Hooks" in w for w in studio._preview["warnings"]))
        self.assertNotIn(".contextforge/hooks/pretooluse-guard.mjs", [f["relativePath"] for f in studio._preview["files"]])
        studio._target_checks["hooks"].setChecked(False)

        # 分类筛选
        studio.cb_filter.setCurrentIndex(studio.cb_filter.findData("workflow"))
        self.assertTrue(studio.cb_filter.currentData() == "workflow")
        studio.cb_filter.setCurrentIndex(0)

        # 新增规则对话框（含 Hook）
        rd = RuleEditDialog(studio, project["id"], None, None, "demo-repo")
        self.assertFalse(rd.ed_hook.isEnabled())
        rd.ed_key.setText("dm-no-group-concat")
        rd.ed_title.setText("达梦禁用 GROUP_CONCAT")
        rd._set_combo_data(rd.cb_category, "db")
        rd._set_combo_data(rd.cb_enforcement, "hook")
        self.assertTrue(rd.ed_hook.isEnabled())
        rd.ed_hook.setText("GROUP_CONCAT")
        rd.ed_preferred.setPlainText("使用 LISTAGG")
        rd.ed_anti.setPlainText("使用 GROUP_CONCAT")
        rd.ed_globs.setPlainText("**/*.xml\nsql/**")
        payload = rd.payload()
        self.assertEqual(payload["enforcement"], "hook")
        self.assertEqual(payload["source"], "manual")
        self.assertEqual(payload["scopeGlobs"], ["**/*.xml", "sql/**"])
        studio._save_rule_payload(payload)
        self.assertTrue(any(r["ruleKey"] == "dm-no-group-concat" for r in studio._rules))

        # 未填必填项时对话框拒绝
        empty_rd = RuleEditDialog(studio, project["id"], None, None, "demo-repo")
        with mock.patch("niuma.modules.forge.views.rule_dialogs.QMessageBox.warning") as warn:
            empty_rd._on_save()
            warn.assert_called_once()

        # 生效路径非全局 -> 生成子目录 AGENTS.md
        backend_rd = RuleEditDialog(studio, project["id"], None, None, "demo-repo")
        backend_rd.ed_key.setText("backend-layer")
        backend_rd.ed_title.setText("后端分层规则")
        backend_rd.ed_preferred.setPlainText("Controller 不写业务逻辑")
        backend_rd.ed_globs.setPlainText("backend/**/*.java")
        studio._save_rule_payload(backend_rd.payload())
        paths = [f["relativePath"] for f in studio._preview["files"]]
        self.assertIn("backend/AGENTS.md", paths)

        # 勾选 hooks 目标后产出护栏脚本
        studio._target_checks["hooks"].setChecked(True)
        paths = [f["relativePath"] for f in studio._preview["files"]]
        self.assertIn(".contextforge/hooks/pretooluse-guard.mjs", paths)
        self.assertIn(".contextforge/hooks/rules.json", paths)
        self.assertIn(".claude/settings.local.json", paths)
        self.assertFalse(studio.tabs_files.isHidden())

        # 禁用规则开关（取消勾选后预览不再包含该规则）
        target_rule = next(r for r in studio._rules if r["ruleKey"] == "dm-no-group-concat")
        studio._toggle_enabled(target_rule, False)
        preview_root = next(f for f in studio._preview["files"] if f["relativePath"] == "AGENTS.md")
        self.assertNotIn("dm-no-group-concat", preview_root["content"])
        # 重新启用后恢复生成 Hook 护栏产物
        studio._toggle_enabled(target_rule, True)
        preview_root = next(f for f in studio._preview["files"] if f["relativePath"] == "AGENTS.md")
        self.assertIn("dm-no-group-concat", preview_root["content"])

        # 写入仓库
        with mock.patch(
            "niuma.modules.forge.views.rule_studio.QMessageBox.question",
            return_value=QMessageBox.StandardButton.Yes,
        ) as question:
            studio._write_compiled()
            question.assert_called_once()
        self.assertTrue(self._wait(lambda: any("已写入" in msg for _lvl, msg in self.logs)))
        self.assertTrue((repo / "AGENTS.md").exists())
        self.assertTrue((repo / "CLAUDE.md").exists())
        self.assertTrue((repo / ".cursor" / "rules" / "workflow.mdc").exists())
        self.assertTrue((repo / "backend" / "AGENTS.md").exists())
        self.assertTrue((repo / ".contextforge" / "hooks" / "pretooluse-guard.mjs").exists())
        self.assertTrue((repo / ".claude" / "settings.local.json").exists())
        content = (repo / "AGENTS.md").read_text(encoding="utf-8")
        self.assertIn("backend/AGENTS.md", content)
        self.assertIn("dm-no-group-concat", content)
        self.assertNotIn("Controller 不写业务逻辑", content)
        self.assertIn("Controller 不写业务逻辑", (repo / "backend" / "AGENTS.md").read_text(encoding="utf-8"))

        # 规则体检
        doc = DoctorDialog(studio, m, project["id"])
        self.assertTrue(self._wait(lambda: doc.report is not None))
        self.assertGreaterEqual(doc.report["score"], 0)
        self.assertEqual(doc.lbl_issue_count.text(), f"{len(doc.report['issues'])} 条")
        self.assertEqual(m.store.get_project(project["id"])["lastAuditScore"], doc.report["score"])
        doc.close()

        # AI 深度冲突诊断
        self.gateway.json_responses = [
            {"conflicts": [{"ruleKeys": ["backend-layer", "verify-before-deliver"], "reason": "示例冲突", "suggestion": "调整"}]}
        ]
        doc2 = DoctorDialog(studio, m, project["id"])
        self.assertTrue(self._wait(lambda: doc2.report is not None))
        doc2.chk_ai.setChecked(True)
        self.assertTrue(
            self._wait(lambda: any(i.get("type") == "conflict" for i in (doc2.report or {}).get("issues", [])))
        )
        self.assertTrue(any("示例冲突" in i.get("message", "") for i in doc2.report["issues"]))
        doc2.close()

        # 踩坑提炼
        self.gateway.json_responses = [lesson_payload()]
        lesson = LessonDialog(studio, m, project["id"])
        lesson.ed_text.setPlainText("AI 又写了 GROUP_CONCAT，应该用 LISTAGG")
        lesson._extract()
        self.assertTrue(self._wait(lambda: lesson.draft is not None))
        self.assertEqual(lesson.draft["source"], "lesson")
        self.assertEqual(lesson.draft["ruleKey"], "dm-no-group-concat")
        edit_after_lesson = RuleEditDialog(studio, project["id"], None, lesson.draft, "demo-repo")
        self.assertEqual(edit_after_lesson.payload()["source"], "lesson")
        self.assertEqual(edit_after_lesson.payload()["enforcement"], "hook")

    def test_doctor_ai_auto_fix(self) -> None:
        m = self.module
        repo = self._make_repo()
        project = m.store.save_project({"name": "demo", "rootPath": str(repo)})
        r1 = m.store.upsert_rule(
            {
                "projectId": project["id"],
                "ruleKey": "no-refactor",
                "title": "最小改动",
                "antiPattern": "改无关文件",
                "preferredPattern": "只改直接相关文件",
            }
        )
        r2 = m.store.upsert_rule(
            {
                "projectId": project["id"],
                "ruleKey": "log-persist",
                "title": "变更记录",
                "preferredPattern": "每次改动写变更记录",
            }
        )
        m.refresh_projects()
        m.set_current_project(project["id"])
        m.show_page("rule_studio")
        studio = m.page("rule_studio")

        doc = DoctorDialog(studio, m, project["id"])
        self.assertTrue(self._wait(lambda: doc.report is not None))
        self.assertFalse(doc.btn_fix.isEnabled())

        # 开启 AI 诊断后出现冲突问题，自动修复按钮可用
        self.gateway.json_responses = [
            {
                "conflicts": [
                    {
                        "ruleKeys": ["no-refactor", "log-persist"],
                        "reason": "变更记录不属于本次需求直接相关的文件",
                        "suggestion": "在最小改动规则中补充豁免",
                    }
                ]
            }
        ]
        doc.chk_ai.setChecked(True)
        self.assertTrue(
            self._wait(
                lambda: any(
                    i.get("type") == "conflict" and i.get("level") == "warn"
                    for i in (doc.report or {}).get("issues", [])
                )
            )
        )
        self.assertTrue(doc.btn_fix.isEnabled())

        # 修复方案预览对话框：展示差异、可勾选，未勾选时不可应用
        plan = {
            "summary": "补充变更记录豁免",
            "fixes": [
                {
                    "ruleId": r1["id"],
                    "projectId": project["id"],
                    "ruleKey": "no-refactor",
                    "title": "最小改动",
                    "before": {
                        "antiPattern": "改无关文件",
                        "preferredPattern": "只改直接相关文件",
                    },
                    "changes": {
                        "antiPattern": "改无关文件（流程要求的变更记录除外）",
                        "preferredPattern": "只改直接相关文件；流程要求的变更记录除外",
                    },
                    "reason": "消解与变更记录规则的冲突",
                }
            ],
        }
        preview = RuleFixDialog(doc, plan)
        self.assertIn("补充变更记录豁免", preview.lbl_summary.text())
        self.assertEqual(len(preview.checked_fixes()), 1)
        self.assertIn("应用修复（1 条）", preview.btn_apply.text())
        preview._checks[0][0].setChecked(False)
        self.assertFalse(preview.btn_apply.isEnabled())
        with mock.patch("niuma.modules.forge.views.doctor_dialog.QMessageBox.warning") as warn:
            preview._on_apply()
            warn.assert_called_once()
        preview._checks[0][0].setChecked(True)
        self.assertTrue(preview.btn_apply.isEnabled())
        preview.close()

        # 点击自动修复：生成方案 → 确认应用 → 自动重新体检
        self.gateway.json_responses = [
            {
                "summary": "补充变更记录豁免",
                "fixes": [
                    {
                        "ruleKey": "no-refactor",
                        "title": "最小改动",
                        "antiPattern": "改无关文件（流程要求的变更记录除外）",
                        "preferredPattern": "只改直接相关文件；流程要求的变更记录除外",
                        "reason": "消解与变更记录规则的冲突",
                    }
                ],
            },
            {"conflicts": []},
        ]
        with mock.patch.object(RuleFixDialog, "exec", return_value=QDialog.DialogCode.Accepted):
            doc._auto_fix()
            self.assertTrue(
                self._wait(
                    lambda: m.store.get_rule(r1["id"])["antiPattern"]
                    == "改无关文件（流程要求的变更记录除外）"
                )
            )
        self.assertTrue(any("已自动修复 1 条规则" in msg for _lvl, msg in self.logs))
        self.assertEqual(m.store.get_rule(r2["id"])["preferredPattern"], "每次改动写变更记录")
        self.assertTrue(
            self._wait(
                lambda: doc.report is not None
                and not any(
                    i.get("type") == "conflict" and i.get("level") == "warn"
                    for i in doc.report.get("issues", [])
                )
            )
        )
        self.assertFalse(doc.btn_fix.isEnabled())
        doc.close()

    def test_rule_transfer_copy_and_move(self) -> None:
        m = self.module
        repo_a = self.base / "repo-a"
        repo_b = self.base / "repo-b"
        repo_a.mkdir()
        repo_b.mkdir()
        source = m.store.save_project({"name": "仓库A", "rootPath": str(repo_a)})
        target = m.store.save_project({"name": "仓库B", "rootPath": str(repo_b)})
        rule = m.store.upsert_rule(
            {
                "projectId": source["id"],
                "ruleKey": "scope-guard",
                "title": "限定改动范围",
                "preferredPattern": "只改本会话范围",
            }
        )
        m.refresh_projects()
        m.set_current_project(source["id"])
        m.show_page("rule_studio")
        studio = m.page("rule_studio")
        self.assertEqual([r["ruleKey"] for r in studio._rules], ["scope-guard"])

        # 对话框默认复制到另一个项目，可切换为迁移
        dlg = RuleTransferDialog(studio, m.store, rule, m.store.list_projects())
        self.assertEqual(dlg.cb_target.count(), 1)
        self.assertEqual(dlg.cb_target.currentData(), target["id"])
        self.assertTrue(dlg.rb_copy.isChecked())
        self.assertEqual(dlg.mode, "copy")
        self.assertEqual(dlg.btn_save.text(), "复制规则")
        self.assertTrue(dlg.btn_save.isEnabled())
        self.assertFalse(dlg.chk_overwrite.isEnabled())
        dlg.rb_move.setChecked(True)
        self.assertEqual(dlg.mode, "move")
        self.assertEqual(dlg.btn_save.text(), "迁移规则")
        dlg.close()

        # 页面执行复制：源项目保留，目标项目新增
        with mock.patch.object(RuleTransferDialog, "exec", return_value=QDialog.DialogCode.Accepted):
            studio._open_transfer_rule(rule)
        self.assertEqual([r["ruleKey"] for r in m.store.list_rules(source["id"])], ["scope-guard"])
        self.assertEqual([r["ruleKey"] for r in m.store.list_rules(target["id"])], ["scope-guard"])
        self.assertTrue(any("已复制规则" in msg and "仓库B" in msg for _lvl, msg in self.logs))

        # 目标已存在同键规则：提示冲突，未勾选覆盖时不允许提交
        dlg2 = RuleTransferDialog(studio, m.store, rule, m.store.list_projects())
        self.assertFalse(dlg2.lbl_conflict.isHidden())
        self.assertTrue(dlg2.chk_overwrite.isEnabled())
        self.assertFalse(dlg2.btn_save.isEnabled())
        dlg2.chk_overwrite.setChecked(True)
        self.assertTrue(dlg2.btn_save.isEnabled())
        self.assertTrue(dlg2.overwrite)
        self.assertIn("将覆盖", dlg2.lbl_conflict.text())
        dlg2.close()

        # 页面执行迁移（覆盖已存在的同键规则）：源项目移除该规则
        fake = mock.MagicMock()
        fake.exec.return_value = QDialog.DialogCode.Accepted
        fake.target_project_id = target["id"]
        fake.mode = "move"
        fake.overwrite = True
        with mock.patch("niuma.modules.forge.views.rule_studio.RuleTransferDialog") as dialog_cls:
            dialog_cls.DialogCode = QDialog.DialogCode
            dialog_cls.return_value = fake
            studio._open_transfer_rule(studio._rules[0])
        self.assertEqual(m.store.list_rules(source["id"]), [])
        self.assertEqual([r["ruleKey"] for r in m.store.list_rules(target["id"])], ["scope-guard"])
        self.assertTrue(any("已迁移规则" in msg for _lvl, msg in self.logs))
        self.assertIsNotNone(studio._preview)

    def test_task_assembler_flow(self) -> None:
        repo, project, spec = self._prepare_project_and_spec()
        m = self.module
        page = m.page("task_assembler")
        m.show_page("task_assembler")
        self.assertEqual(page.cb_specs.currentData(), None)
        self.assertFalse(page.btn_assemble.isEnabled())
        self.assertFalse(page.btn_copy.isEnabled())

        page.select_spec(spec["id"])
        self.assertEqual(page._selected["id"], spec["id"])
        self.assertFalse(page.card_selected.isHidden())
        self.assertEqual(page.cb_specs.currentData(), spec["id"])
        self.assertTrue(page.btn_assemble.isEnabled())
        self.assertEqual(page.lbl_target_name.text(), project["name"])
        self.assertIn(str(repo), page.lbl_target_path.text())

        page._assemble()
        self.assertTrue(self._wait(lambda: bool(page._dev_prompt)))
        self.assertEqual(page._result_stack.currentIndex(), 2)
        self.assertEqual(page.btn_write.text(), f"写入仓库 .contextforge/tasks/{spec['specNo']}.md")
        self.assertTrue(page.btn_copy.isEnabled())
        self.assertIn("研发提示词正文", page.view_prompt.toPlainText())
        self.assertTrue(any("装配完成" in msg for _lvl, msg in self.logs))

        page._copy_prompt()
        self.assertEqual(QApplication.clipboard().text(), page._dev_prompt)

        page._write_task()
        task_file = repo / ".contextforge" / "tasks" / f"{spec['specNo']}.md"
        self.assertTrue(self._wait(lambda: any("已写入任务单" in msg for _lvl, msg in self.logs)))
        self.assertEqual(task_file.read_text(encoding="utf-8"), page._dev_prompt)

        # 导入口令（同单号自动生成 -IMP2）
        token = m.engine.export_token(spec["id"])
        page._set_source_mode("token")
        page.ed_token.setPlainText(token)
        page._import_token()
        self.assertTrue(
            self._wait(lambda: page._selected is not None and page._selected["specNo"].endswith("-IMP2"))
        )
        self.assertEqual(page._selected["status"], "confirmed")
        self.assertTrue(any("已导入口令" in msg for _lvl, msg in self.logs))

        # 非法口令提示
        page.ed_token.setPlainText("ABC123")
        with mock.patch("niuma.modules.forge.views.task_assembler.QMessageBox.warning") as warn:
            page._import_token()
            self.assertTrue(self._wait(lambda: warn.called))
            self.assertIn("CFSPEC1", warn.call_args[0][2])

    def test_settings_page_models_mcp_shortcut(self) -> None:
        m = self.module
        page = m.page("settings")
        m.show_page("settings")
        self.assertFalse(page.lbl_no_profiles.isHidden())
        self.assertTrue(page._roles_widget.isHidden())
        self.assertIn("未配置模型", m.lbl_model.text())

        page._add_profile()
        self.assertEqual(len(page._profile_rows), 1)
        row = page._profile_rows[0]
        self.assertTrue(page.lbl_no_profiles.isHidden())
        self.assertFalse(page._roles_widget.isHidden())
        row["name"].setText("内网 Qwen")
        row["modelName"].setText("qwen2.5-32b")
        row["baseUrl"].setText("http://127.0.0.1:1/v1")

        # 测试连通性
        page._test_profile(row["id"])
        self.assertTrue(
            self._wait(lambda: page._test_results.get(row["id"], {}).get("ok") is True)
        )
        self.assertIn("连接成功", row["result"].text())
        self.assertIn("延迟 12 ms", row["result"].text())

        # 失败结果展示
        self.gateway.test_result = {"ok": False, "latencyMs": 5, "message": "HTTP 500"}
        stale_row = next(r for r in page._profile_rows if r["id"] == row["id"])
        page._test_profile(stale_row["id"])
        self.assertTrue(self._wait(lambda: "连接失败" in stale_row["result"].text()))
        self.assertIn("HTTP 500", stale_row["result"].text())

        # 必填校验
        stale_row["baseUrl"].setText("")
        with mock.patch("niuma.modules.forge.views.settings.QMessageBox.warning") as warn:
            page._test_profile(stale_row["id"])
            warn.assert_called_once()
        stale_row["baseUrl"].setText("http://127.0.0.1:1/v1")

        # 角色绑定 + 保存
        page.cb_fast.setCurrentIndex(page.cb_fast.findData(row["id"]))
        page.cb_strong.setCurrentIndex(page.cb_strong.findData(row["id"]))
        page._save_llm()
        settings = m.store.get_settings()
        self.assertEqual(settings["llm"]["profiles"][0]["name"], "内网 Qwen")
        self.assertEqual(settings["llm"]["profiles"][0]["temperature"], 0.2)
        self.assertEqual(settings["llm"]["fastProfileId"], row["id"])
        self.assertEqual(settings["llm"]["strongProfileId"], row["id"])
        self.assertIn("内网 Qwen", m.model_summary())
        self.assertEqual(m.lbl_model.text(), "模型：内网 Qwen")
        self.assertTrue(any("模型配置已保存" in msg for _lvl, msg in self.logs))

        # MCP 端口修改并重启
        new_port = _free_port()
        page.sp_mcp_port.setValue(new_port)
        page._save_mcp()
        self.assertTrue(m.mcp_status["running"])
        self.assertEqual(m.mcp_status["port"], new_port)
        self.assertIn("运行中", page.lbl_mcp_status.text())
        self.assertIn(str(new_port), page.lbl_mcp_status.text())
        self.assertEqual(m.store.get_settings()["mcp"]["port"], new_port)

        # 全局快捷键：关闭后不注册
        page.chk_shortcut.setChecked(False)
        page._save_shortcut()
        self.assertFalse(m.store.get_settings()["shortcut"]["enabled"])
        self.assertTrue(any("快捷键配置已保存" in msg for _lvl, msg in self.logs))

        # 删除配置
        rows_before = len(page._profile_rows)
        page._remove_profile(page._profile_rows[0]["id"])
        self.assertEqual(len(page._profile_rows), rows_before - 1)
        self.assertTrue(page.lbl_no_profiles.isHidden() is False)

    def test_module_close_is_idempotent(self) -> None:
        self.module.on_close()
        self.module.on_close()
        self.assertFalse(self.module.mcp.get_status()["running"])


if __name__ == "__main__":
    unittest.main()
