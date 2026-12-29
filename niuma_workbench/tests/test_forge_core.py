"""提示词工坊核心层测试：存储 / 扫描器 / 编译器 / 体检 / 交接包 / 业务引擎。"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from niuma.modules.forge.compiler import (
    EXCLUDE_BEGIN,
    EXCLUDE_END,
    apply_managed_exclude,
    compile_rules,
    count_lines,
    write_compiled_files,
)
from niuma.modules.forge.doctor import (
    apply_rule_fixes,
    run_ai_rule_fix,
    run_static_doctor,
    score_from_issues,
)
from niuma.modules.forge.engine import BizEngine, recall_glossary
from niuma.modules.forge.llm import extract_json_text
from niuma.modules.forge.scanner import scan_repository
from niuma.modules.forge.schemas import (
    SchemaError,
    parse_clarify_result,
    parse_delta_spec,
    parse_doctor_ai_conflict,
    parse_doctor_ai_fix,
    parse_glossary_import,
    parse_lesson_output,
    parse_spec_compiler_output,
    parse_transfer_packet,
)
from niuma.modules.forge.store import ForgeStore
from niuma.modules.forge.transfer import (
    TOKEN_PREFIX,
    build_transfer_packet,
    decode_transfer_token,
    encode_transfer_token,
    parse_transfer_file,
    serialize_packet,
)

_SEQ = 0


def make_project(**overrides):
    base = {
        "id": 1,
        "projectCode": "demo",
        "name": "Demo 项目",
        "rootPath": "/tmp/demo",
        "techStack": {
            "languages": ["Java"],
            "frameworks": ["Spring Boot"],
            "databases": ["达梦 DM"],
            "buildTools": ["Maven"],
        },
        "verifyCmds": [{"label": "后端编译", "command": "mvn compile -DskipTests", "scope": "backend"}],
        "goldenFiles": [{"path": "src/Main.java", "purpose": "入口示范"}],
        "rootLineBudget": 120,
        "localOnlyDefault": True,
    }
    base.update(overrides)
    return base


def make_rule(**overrides):
    global _SEQ
    _SEQ += 1
    base = {
        "id": _SEQ,
        "projectId": 1,
        "ruleKey": f"rule-{_SEQ}",
        "title": f"规则 {_SEQ}",
        "category": "general",
        "scopeGlobs": ["**/*"],
        "severity": "must",
        "enforcement": "prompt",
        "antiPattern": "禁止的做法",
        "preferredPattern": "推荐的做法",
        "verifyCmd": "",
        "hookPattern": "",
        "source": "manual",
        "enabled": True,
        "sortOrder": 100,
    }
    base.update(overrides)
    return base


def make_spec(**overrides):
    base = {
        "id": 1,
        "specNo": "REQ-20261223-001",
        "projectId": None,
        "title": "导出按钮增加部门过滤",
        "scenario": "feature_mod",
        "rawInput": "列表页加个导出按钮，要按部门过滤",
        "matchedGlossary": [],
        "clarifyQuestions": [],
        "clarifyAnswers": {},
        "customNotes": {},
        "bizChecklistMd": "| 项 | 结论 |\n| --- | --- |\n| 导出范围 | 当前筛选条件 |",
        "deltaSpec": {
            "summary": "列表页新增按当前筛选条件导出",
            "targetModules": ["订单列表页"],
            "scopeAndFilters": ["按当前筛选条件导出（AND 关系）"],
            "functionalChanges": [
                {
                    "item": "导出按钮",
                    "trigger": "点击导出按钮",
                    "behavior": "导出当前筛选条件下的全部记录为 Excel",
                    "stateConstraints": "仅已审核状态可导出",
                    "exceptionAndIdempotency": "重复点击防抖 3 秒",
                }
            ],
            "dataWriteback": [],
            "explicitNonGoals": ["不改变列表查询逻辑"],
            "glossaryMappings": [{"bizTerm": "部门", "codeMapping": "sys_dept.dept_id"}],
            "acceptanceCriteria": ["导出文件包含当前筛选条件下的全部记录"],
        },
        "bizPromptMd": "请实现订单列表导出功能……",
        "devPromptMd": "",
        "status": "confirmed",
        "createdAt": "2026-12-23 10:00:00",
        "updatedAt": "2026-12-23 10:00:00",
    }
    base.update(overrides)
    return base


class FakeGateway:
    """可编排的假模型网关，用于测试业务引擎与 MCP。"""

    def __init__(self) -> None:
        self.json_responses = []
        self.stream_response = "## 1. 任务目标与业务边界\n研发提示词正文"
        self.calls = []

    def chat_json(self, *, system, user, parser, role="strong", temperature=None, max_tokens=None):
        self.calls.append(("chat_json", role, system, user))
        response = self.json_responses.pop(0)
        return parser(response)

    def chat_completion_stream(self, messages, *, role="strong", profile=None, temperature=None, max_tokens=None):
        self.calls.append(("stream", role, messages))
        return self.stream_response


# ----------------------------------------------------------------------
# SQLite 存储与 DAO
# ----------------------------------------------------------------------
class TestForgeStore(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "context-forge.db"
        self.store = ForgeStore(self.db_path)

    def tearDown(self) -> None:
        self.store.close()
        self.tmp.cleanup()

    def test_init_six_tables_and_user_version(self) -> None:
        self.assertEqual(
            self.store.table_names(),
            [
                "ctx_audit_log",
                "ctx_biz_spec",
                "ctx_glossary",
                "ctx_project",
                "ctx_rule_card",
                "ctx_settings",
            ],
        )
        self.assertEqual(self.store.user_version(), 1)
        self.assertEqual(self.store.journal_mode().lower(), "wal")
        self.assertEqual(self.store._run_migrations(), 0)

    def test_project_save_update_cascade_delete(self) -> None:
        p1 = self.store.save_project({"name": "Demo App", "rootPath": "D:/demo"})
        self.assertEqual(p1["projectCode"], "demo-app")
        p2 = self.store.save_project({"name": "Demo App", "rootPath": "D:/demo2"})
        self.assertEqual(p2["projectCode"], "demo-app-2")
        updated = self.store.save_project(
            {
                "id": p1["id"],
                "name": "Demo App Renamed",
                "rootPath": "D:/demo",
                "rootLineBudget": 80,
                "techStack": {"languages": ["Java"], "frameworks": [], "databases": [], "buildTools": ["Maven"]},
            }
        )
        self.assertEqual(updated["name"], "Demo App Renamed")
        self.assertEqual(updated["rootLineBudget"], 80)
        self.assertEqual(updated["techStack"]["languages"], ["Java"])
        # 下级规则随项目级联删除
        self.store.upsert_rule({"projectId": p2["id"], "ruleKey": "r", "title": "t", "preferredPattern": "p"})
        self.assertTrue(self.store.delete_project(p2["id"]))
        self.assertEqual(self.store.list_projects(), [updated])
        self.assertEqual(self.store.list_rules(p2["id"]), [])

    def test_rule_upsert_idempotent_and_partial_update(self) -> None:
        project = self.store.save_project({"name": "Demo", "rootPath": "D:/demo"})
        created = self.store.upsert_rule(
            {
                "projectId": project["id"],
                "ruleKey": "no-edit-history-migration",
                "title": "禁止修改历史迁移脚本",
                "preferredPattern": "新增迁移脚本",
                "source": "scan",
            }
        )
        self.assertTrue(created["enabled"])
        self.assertEqual(created["scopeGlobs"], ["**/*"])
        updated = self.store.upsert_rule(
            {
                "projectId": project["id"],
                "ruleKey": "no-edit-history-migration",
                "title": "禁止修改历史迁移脚本（已更新）",
                "enabled": False,
            }
        )
        self.assertEqual(updated["id"], created["id"])
        self.assertIn("已更新", updated["title"])
        self.assertFalse(updated["enabled"])
        self.assertEqual(updated["preferredPattern"], "新增迁移脚本")
        self.assertEqual(len(self.store.list_rules(project["id"])), 1)
        self.assertTrue(self.store.delete_rule(created["id"]))

        with self.assertRaises(ValueError):
            self.store.upsert_rule({"projectId": project["id"], "ruleKey": "x", "title": "t", "preferredPattern": "  "})

    def test_rule_transfer_copy_move_conflict_and_overwrite(self) -> None:
        source = self.store.save_project({"name": "Source", "rootPath": "D:/source"})
        target = self.store.save_project({"name": "Target", "rootPath": "D:/target"})
        rule = self.store.upsert_rule(
            {
                "projectId": source["id"],
                "ruleKey": "session-boundary",
                "title": "限定改动范围",
                "category": "workflow",
                "scopeGlobs": ["src/**", "app/**"],
                "severity": "should",
                "enforcement": "hybrid",
                "antiPattern": "越界修改",
                "preferredPattern": "只改本会话范围",
                "verifyCmd": "pytest",
                "hookPattern": "scope-guard",
                "source": "lesson",
                "enabled": False,
                "sortOrder": 7,
            }
        )

        # 复制：目标新增一份，源项目保留
        copied = self.store.transfer_rule(rule["id"], target["id"], mode="copy")
        self.assertNotEqual(copied["id"], rule["id"])
        self.assertEqual(copied["projectId"], target["id"])
        self.assertEqual(copied["ruleKey"], "session-boundary")
        self.assertEqual(copied["title"], "限定改动范围")
        self.assertEqual(copied["scopeGlobs"], ["src/**", "app/**"])
        self.assertEqual(copied["enforcement"], "hybrid")
        self.assertEqual(copied["hookPattern"], "scope-guard")
        self.assertEqual(copied["source"], "lesson")
        self.assertFalse(copied["enabled"])
        self.assertEqual(copied["sortOrder"], 7)
        self.assertEqual(len(self.store.list_rules(source["id"])), 1)

        # 目标同键冲突：默认拒绝且不改动任何数据
        self.store.upsert_rule(
            {"id": rule["id"], "projectId": source["id"], "title": "限定改动范围 V2", "enabled": True}
        )
        with self.assertRaises(ValueError):
            self.store.transfer_rule(rule["id"], target["id"], mode="copy")
        self.assertEqual(self.store.get_rule(copied["id"])["title"], "限定改动范围")
        self.assertEqual(len(self.store.list_rules(source["id"])), 1)

        # overwrite=True 覆盖目标规则内容（保留目标规则 ID），源规则仍存在
        overwritten = self.store.transfer_rule(rule["id"], target["id"], mode="copy", overwrite=True)
        self.assertEqual(overwritten["id"], copied["id"])
        self.assertEqual(overwritten["title"], "限定改动范围 V2")
        self.assertTrue(overwritten["enabled"])
        self.assertEqual(len(self.store.list_rules(source["id"])), 1)
        self.assertEqual(len(self.store.list_rules(target["id"])), 1)

        # 迁移：从源项目移除，仅保留在目标项目
        moved = self.store.transfer_rule(rule["id"], target["id"], mode="move", overwrite=True)
        self.assertEqual(moved["id"], copied["id"])
        self.assertEqual(self.store.list_rules(source["id"]), [])
        self.assertEqual([r["id"] for r in self.store.list_rules(target["id"])], [copied["id"]])

        # 迁移另一条同键规则到已有同键规则的目标：不覆盖时拒绝，源规则保留
        other = self.store.upsert_rule(
            {"projectId": source["id"], "ruleKey": "session-boundary", "title": "另一份", "preferredPattern": "p"}
        )
        with self.assertRaises(ValueError):
            self.store.transfer_rule(other["id"], target["id"], mode="move")
        self.assertIsNotNone(self.store.get_rule(other["id"]))
        self.assertEqual(self.store.get_rule(copied["id"])["title"], "限定改动范围 V2")
        moved2 = self.store.transfer_rule(other["id"], target["id"], mode="move", overwrite=True)
        self.assertEqual(moved2["id"], copied["id"])
        self.assertEqual(moved2["title"], "另一份")
        self.assertIsNone(self.store.get_rule(other["id"]))

        # 非法参数
        with self.assertRaises(ValueError):
            self.store.transfer_rule(rule["id"], target["id"], mode="invalid")
        with self.assertRaises(ValueError):
            self.store.transfer_rule(99999, target["id"])
        with self.assertRaises(ValueError):
            self.store.transfer_rule(copied["id"], target["id"])
        with self.assertRaises(ValueError):
            self.store.transfer_rule(copied["id"], 99999)

    def test_glossary_scope_dedupe_and_recall(self) -> None:
        project = self.store.save_project({"name": "Demo", "rootPath": "D:/demo"})
        g = self.store.upsert_glossary(
            {
                "bizTerm": "部门",
                "aliases": ["组织", "科室"],
                "definition": "系统中的行政组织单元",
                "codeMapping": "sys_dept.dept_id",
            }
        )
        self.assertIsNone(g["projectId"])
        self.store.upsert_glossary({"projectId": project["id"], "bizTerm": "工单", "definition": "业务流程单据"})
        self.assertEqual(len(self.store.list_glossary(None)), 1)
        self.assertEqual(len(self.store.list_glossary(project["id"])), 2)
        self.assertEqual(len(self.store.list_glossary()), 2)

        recalled = recall_glossary(self.store, "我要按部门统计每个科室的工单数量", project["id"])
        terms = [r["bizTerm"] for r in recalled]
        self.assertIn("部门", terms)
        self.assertIn("工单", terms)
        self.assertEqual(terms[0], "部门")

        exported = self.store.export_glossary_text(None)
        self.assertEqual(len(json.loads(exported)), 1)
        imported, skipped = self.store.import_glossary_text(
            json.dumps([{"bizTerm": "部门"}, {"bizTerm": "订单", "aliases": ["单据"]}])
        )
        self.assertEqual((imported, skipped), (1, 1))
        with self.assertRaises(ValueError):
            self.store.import_glossary_text("")
        with self.assertRaises(ValueError):
            self.store.import_glossary_text("not json")
        with self.assertRaises(ValueError) as ctx:
            self.store.import_glossary_text('[{"aliases": []}]')
        self.assertIn("词典 JSON 校验失败", str(ctx.exception))
        # 兼容 { entries: [...] } 包装
        imported, skipped = self.store.import_glossary_text(
            json.dumps({"entries": [{"bizTerm": "订单"}]}), project["id"]
        )
        self.assertEqual((imported, skipped), (1, 0))

    def test_spec_lifecycle_and_spec_no(self) -> None:
        created = self.store.create_spec(
            {"specNo": "DRAFT-abc", "title": "测试需求", "scenario": "feature_mod", "rawInput": "口语需求"}
        )
        self.assertEqual(created["status"], "draft")
        no1 = self.store.next_spec_no(datetime(2026, 11, 23))
        self.assertEqual(no1, "REQ-20261123-001")
        confirmed = self.store.update_spec(created["id"], {"specNo": no1, "status": "confirmed"})
        self.assertEqual(confirmed["specNo"], no1)
        self.assertEqual(self.store.next_spec_no(datetime(2026, 11, 23)), "REQ-20261123-002")
        self.assertEqual(self.store.ensure_unique_spec_no(no1), "REQ-20261123-001-IMP2")
        self.assertEqual(len(self.store.list_spec_summaries()), 1)
        self.assertTrue(self.store.delete_spec(created["id"]))
        self.assertIsNone(self.store.get_spec(created["id"]))

    def test_audit_and_settings(self) -> None:
        project = self.store.save_project({"name": "Demo", "rootPath": "D:/demo"})
        self.store.insert_audit(project["id"], 90, 60, [])
        self.store.insert_audit(
            project["id"],
            70,
            130,
            [{"level": "warn", "type": "budget_exceeded", "message": "超预算", "suggestion": "精简"}],
        )
        latest = self.store.get_latest_audit(project["id"])
        self.assertEqual(latest["score"], 70)
        self.assertEqual(latest["issues"][0]["type"], "budget_exceeded")
        self.assertEqual(self.store.get_project(project["id"])["lastAuditScore"], 70)

        self.assertEqual(self.store.get_settings()["mcp"]["port"], 17890)
        settings = self.store.save_settings({"ui": {"theme": "dark"}, "mcp": {"port": 18000}})
        self.assertEqual(settings["ui"]["theme"], "dark")
        self.assertEqual(settings["ui"]["mode"], "biz")
        self.assertEqual(settings["mcp"]["port"], 18000)
        with self.assertRaises(ValueError) as ctx:
            self.store.resolve_profile("strong")
        self.assertIn("尚未配置模型", str(ctx.exception))
        self.store.save_settings(
            {
                "llm": {
                    "profiles": [
                        {"id": "p1", "name": "快", "baseUrl": "http://x/v1", "apiKey": "", "modelName": "m1"},
                        {"id": "p2", "name": "强", "baseUrl": "http://x/v1", "apiKey": "", "modelName": "m2"},
                    ],
                    "fastProfileId": "p1",
                    "strongProfileId": "p2",
                }
            }
        )
        self.assertEqual(self.store.resolve_profile("fast")["id"], "p1")
        self.assertEqual(self.store.resolve_profile("strong")["id"], "p2")


# ----------------------------------------------------------------------
# 扫描器
# ----------------------------------------------------------------------
class TestScanner(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _write(self, rel: str, content: str) -> None:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    @staticmethod
    def _java(lines: int) -> str:
        body = ["package com.example.demo.service;", "public class DemoService {"]
        for i in range(lines - 3):
            body.append(f"  // 业务处理步骤 {i}，保证文件具备足够行数用于抽样")
        body.append("}")
        return "\n".join(body)

    def test_java_vue_repo_full_detection(self) -> None:
        self._write(
            "pom.xml",
            """<project>
        <dependencies>
          <dependency><artifactId>spring-boot-starter-web</artifactId></dependency>
          <dependency><artifactId>mybatis-plus-boot-starter</artifactId></dependency>
          <dependency><artifactId>DmJdbcDriver18</artifactId></dependency>
          <dependency><artifactId>mysql-connector-j</artifactId></dependency>
          <dependency><artifactId>spring-boot-starter-data-redis</artifactId></dependency>
          <dependency><artifactId>activiti-engine</artifactId></dependency>
        </dependencies>
      </project>""",
        )
        self._write(
            "package.json",
            json.dumps(
                {
                    "name": "demo-web",
                    "scripts": {"lint": "eslint .", "typecheck": "vue-tsc --noEmit", "test": "vitest", "build": "vite build"},
                    "dependencies": {"vue": "^3.5.0", "element-plus": "^2.0.0"},
                    "devDependencies": {"typescript": "^5.0.0", "vite": "^7.0.0", "tailwindcss": "^4.0.0"},
                }
            ),
        )
        self._write("backend/src/main/java/com/example/demo/controller/OrderController.java", self._java(120))
        self._write("backend/src/main/java/com/example/demo/service/OrderService.java", self._java(150))
        self._write("backend/src/main/java/com/example/demo/enums/OrderStatus.java", self._java(60))
        self._write("backend/src/main/resources/db/migration/V1__init.sql", "create table t(id int);\n")
        self._write("sql/report.sql", "select 1;\n")
        self._write("frontend/src/views/OrderList.vue", f"<template>\n  <div>{'订单列表 ' * 400}</div>\n</template>\n")
        self._write("dist/bundle.js", "console.log(1)\n" * 100)
        self._write("node_modules/pkg/index.js", "module.exports = 1\n" * 100)
        self._write("target/classes/App.class", "x")

        report = scan_repository(str(self.root))
        self.assertEqual(report["rootPath"], str(self.root))
        stack = report["techStack"]
        for lang in ("Java", "JavaScript", "TypeScript"):
            self.assertIn(lang, stack["languages"])
        for fw in ("Spring Boot", "MyBatis-Plus", "Activiti", "Vue", "Element Plus", "Tailwind CSS"):
            self.assertIn(fw, stack["frameworks"])
        for db in ("达梦 DM", "MySQL", "Redis"):
            self.assertIn(db, stack["databases"])
        for bt in ("Maven", "npm", "Vite"):
            self.assertIn(bt, stack["buildTools"])

        commands = [c["command"] for c in report["verifyCmds"]]
        for expected in (
            "mvn compile -DskipTests",
            "mvn test -Dtest=<目标测试类>",
            "npm run lint",
            "npm run typecheck",
            "npm run test",
            "npm run build",
        ):
            self.assertIn(expected, commands)
        lint = next(c for c in report["verifyCmds"] if c["command"] == "npm run lint")
        self.assertEqual(lint["scope"], "frontend")

        structure = report["structure"]
        for key in (
            "hasDbMigration",
            "hasSqlDir",
            "hasEnumsDir",
            "hasControllersDir",
            "hasServicesDir",
            "hasViewsDir",
        ):
            self.assertTrue(structure[key], key)
        self.assertEqual(structure["fileCount"], 8)

        self.assertGreaterEqual(len(report["goldenFiles"]), 1)
        self.assertLessEqual(len(report["goldenFiles"]), 6)
        for golden in report["goldenFiles"]:
            self.assertFalse(golden["path"].startswith(("dist/", "node_modules/", "target/")))

        keys = [r["ruleKey"] for r in report["draftRules"]]
        self.assertGreaterEqual(len(report["draftRules"]), 4)
        self.assertLessEqual(len(report["draftRules"]), 6)
        for key in (
            "verify-before-deliver",
            "no-edit-history-migration",
            "db-dialect-compat",
            "reuse-existing-enum",
            "frontend-keep-conventions",
        ):
            self.assertIn(key, keys)
        for draft in report["draftRules"]:
            self.assertTrue(draft["title"])
            self.assertTrue(draft["preferredPattern"])
            self.assertEqual(draft["source"], "scan")

    def test_python_repo_and_empty_dir_and_errors(self) -> None:
        self._write("requirements.txt", "fastapi==0.115.0\npytest==8.0.0\n")
        self._write("pyproject.toml", '[project]\nname = "demo"\n')
        report = scan_repository(str(self.root))
        self.assertIn("Python", report["techStack"]["languages"])
        self.assertIn("FastAPI", report["techStack"]["frameworks"])
        self.assertIn("pytest -q", [c["command"] for c in report["verifyCmds"]])

        empty_tmp = tempfile.TemporaryDirectory()
        try:
            empty_report = scan_repository(empty_tmp.name)
            self.assertGreater(len(empty_report["warnings"]), 0)
            self.assertIn("no-unsolicited-refactor", [r["ruleKey"] for r in empty_report["draftRules"]])
            self.assertEqual(empty_report["goldenFiles"], [])
        finally:
            empty_tmp.cleanup()

        with self.assertRaises(ValueError) as ctx:
            scan_repository(os.path.join(self.tmp.name, "not-exists-xyz"))
        self.assertIn("目录不存在", str(ctx.exception))
        with self.assertRaises(ValueError):
            scan_repository("")


# ----------------------------------------------------------------------
# 编译器
# ----------------------------------------------------------------------
class TestCompiler(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_multi_dialect_outputs(self) -> None:
        project = make_project()
        global_must = make_rule(
            ruleKey="verify-before-deliver", title="交付前必须运行验证命令", severity="must", sortOrder=10
        )
        module_db = make_rule(
            ruleKey="db-no-group-concat",
            title="达梦不兼容 GROUP_CONCAT",
            category="db",
            scopeGlobs=["backend/**/*.java"],
            severity="must",
            enforcement="hybrid",
            hookPattern="GROUP_CONCAT",
            antiPattern="在达梦 SQL 中使用 GROUP_CONCAT",
            preferredPattern="使用 LISTAGG 或 WM_CONCAT",
        )
        disabled = make_rule(ruleKey="disabled-rule", title="被禁用的规则", enabled=False)

        out = compile_rules(
            project,
            [global_must, module_db, disabled],
            ["agents_md", "claude_md", "cursor_mdc", "hooks"],
        )
        by_path = {f["relativePath"]: f for f in out["files"]}
        root = by_path["AGENTS.md"]
        self.assertIn("# AGENTS.md — Demo 项目", root["content"])
        self.assertIn("## 验证命令", root["content"])
        self.assertIn("mvn compile -DskipTests", root["content"])
        self.assertIn("verify-before-deliver", root["content"])
        self.assertNotIn("达梦不兼容 GROUP_CONCAT", root["content"])
        self.assertIn("backend/AGENTS.md", root["content"])
        self.assertNotIn("disabled-rule", root["content"])
        self.assertEqual(out["rootLineCount"], count_lines(out["rootContent"]))
        self.assertLessEqual(out["rootLineCount"], 120)
        self.assertFalse(out["overBudget"])

        backend = by_path["backend/AGENTS.md"]
        self.assertEqual(backend["target"], "agents_md")
        self.assertIn("db-no-group-concat", backend["content"])
        self.assertIn("LISTAGG", backend["content"])

        claude = by_path["CLAUDE.md"]
        self.assertEqual(claude["target"], "claude_md")
        self.assertIn("@AGENTS.md", claude["content"])
        self.assertIn("先只读排查", claude["content"])

        mdc_db = by_path[".cursor/rules/db.mdc"]
        self.assertEqual(mdc_db["target"], "cursor_mdc")
        self.assertTrue(mdc_db["content"].startswith("---\n"))
        self.assertIn("globs: backend/**/*.java", mdc_db["content"])
        self.assertIn("alwaysApply: false", mdc_db["content"])
        mdc_general = by_path[".cursor/rules/general.mdc"]
        self.assertIn("alwaysApply: true", mdc_general["content"])
        self.assertIn("globs: **/*", mdc_general["content"])

        self.assertIn("PreToolUse", by_path[".claude/settings.local.json"]["content"])
        guard = by_path[".contextforge/hooks/pretooluse-guard.mjs"]["content"]
        self.assertIn("rules.json", guard)
        self.assertIn("process.exit(2)", guard)
        self.assertIn("db-no-group-concat", by_path[".contextforge/hooks/rules.json"]["content"])
        self.assertIn(".git/hooks/pre-commit", by_path[".contextforge/hooks/pre-commit"]["content"])

    def test_hooks_skipped_without_hook_rules(self) -> None:
        out = compile_rules(make_project(), [make_rule(ruleKey="plain")], ["hooks"])
        self.assertEqual(len(out["files"]), 0)
        self.assertTrue(any("Hooks" in w for w in out["warnings"]))

    def test_budget_overflow_to_docs_agents(self) -> None:
        project = make_project(rootLineBudget=45)
        rules = [make_rule(ruleKey="keep-must", title="核心必须规则", severity="must", sortOrder=1)]
        for i in range(6):
            rules.append(
                make_rule(
                    ruleKey=f"info-{i}",
                    title=f"提示级规则 {i}",
                    severity="info",
                    antiPattern=f"提示级反例 {i}",
                    preferredPattern=f"提示级推荐做法 {i}",
                    sortOrder=50 + i,
                )
            )
        out = compile_rules(project, rules, ["agents_md"])
        self.assertFalse(out["overBudget"])
        self.assertGreater(len(out["movedRuleKeys"]), 0)
        self.assertLessEqual(out["rootLineCount"], 45)
        by_path = {f["relativePath"]: f for f in out["files"]}
        self.assertIn("keep-must", by_path["AGENTS.md"]["content"])
        self.assertIn("docs/AGENTS.md", by_path["AGENTS.md"]["content"])
        self.assertIn(out["movedRuleKeys"][0], by_path["docs/AGENTS.md"]["content"])
        self.assertTrue(any("docs/AGENTS.md" in w for w in out["warnings"]))

    def test_only_selected_targets_but_root_count_always(self) -> None:
        out = compile_rules(make_project(), [make_rule()], ["claude_md"])
        self.assertEqual([f["relativePath"] for f in out["files"]], ["CLAUDE.md"])
        self.assertGreater(out["rootLineCount"], 0)
        self.assertEqual(out["budget"], 120)

    def test_apply_managed_exclude_idempotent(self) -> None:
        original = "# user content\n*.tmp\n"
        once = apply_managed_exclude(original, ["/AGENTS.md", "/CLAUDE.md"])
        self.assertIn("# user content", once)
        self.assertIn(EXCLUDE_BEGIN, once)
        self.assertIn("/AGENTS.md", once)
        self.assertIn(EXCLUDE_END, once)
        twice = apply_managed_exclude(once, ["/AGENTS.md", "/CLAUDE.md"])
        self.assertEqual(twice, once)
        replaced = apply_managed_exclude(once, ["/AGENTS.md"])
        self.assertNotIn("/CLAUDE.md", replaced)
        self.assertEqual(replaced.count(EXCLUDE_BEGIN), 1)
        removed = apply_managed_exclude(replaced, None)
        self.assertEqual(removed, "# user content\n*.tmp\n")

    def test_write_git_repo_and_exclude_toggle(self) -> None:
        root = self.root
        (root / ".git" / "info").mkdir(parents=True)
        (root / ".git" / "info" / "exclude").write_text("# git exclude\nuser-file.txt\n", encoding="utf-8")
        project = make_project(rootPath=str(root))
        out = compile_rules(
            project,
            [make_rule(ruleKey="only", title="规则", hookPattern="x", enforcement="hook")],
            ["agents_md", "claude_md"],
        )
        first = write_compiled_files(str(root), out, True)
        self.assertTrue(first["isGitRepo"])
        self.assertTrue(first["excludedUpdated"])
        self.assertIn("AGENTS.md", first["writtenPaths"])
        self.assertIn("CLAUDE.md", first["writtenPaths"])
        self.assertTrue((root / "AGENTS.md").exists())
        self.assertTrue((root / "CLAUDE.md").exists())
        exclude_path = root / ".git" / "info" / "exclude"
        exclude1 = exclude_path.read_text(encoding="utf-8")
        self.assertIn("# git exclude", exclude1)
        self.assertIn("/AGENTS.md", exclude1)
        self.assertIn(EXCLUDE_BEGIN, exclude1)
        self.assertEqual(exclude1.count(EXCLUDE_BEGIN), 1)

        write_compiled_files(str(root), out, True)
        self.assertEqual(exclude_path.read_text(encoding="utf-8"), exclude1)

        off = write_compiled_files(str(root), out, False)
        self.assertTrue(off["excludedUpdated"])
        exclude3 = exclude_path.read_text(encoding="utf-8")
        self.assertNotIn(EXCLUDE_BEGIN, exclude3)
        self.assertIn("user-file.txt", exclude3)

    def test_write_non_git_and_path_traversal(self) -> None:
        project = make_project(rootPath=str(self.root))
        out = compile_rules(project, [make_rule()], ["agents_md"])
        result = write_compiled_files(str(self.root), out, True)
        self.assertFalse(result["isGitRepo"])
        self.assertFalse(result["excludedUpdated"])
        self.assertIn("AGENTS.md", result["writtenPaths"])
        self.assertTrue(any("不是 Git 仓库" in w for w in result["warnings"]))

        evil = compile_rules(project, [make_rule()], ["agents_md"])
        evil["files"].append(
            {"relativePath": "../evil.txt", "target": "agents_md", "content": "x", "lineCount": 1, "existsOnDisk": False}
        )
        with self.assertRaises(ValueError) as ctx:
            write_compiled_files(str(self.root), evil, False)
        self.assertIn("仓库外部路径", str(ctx.exception))


# ----------------------------------------------------------------------
# 规则体检
# ----------------------------------------------------------------------
class TestDoctor(unittest.TestCase):
    def test_clean_project_scores_100(self) -> None:
        project = make_project(goldenFiles=[{"path": "src/Main.java", "purpose": "入口"}])
        rules = [
            make_rule(
                ruleKey="a",
                title="规则甲",
                preferredPattern="参考 @src/Main.java 的写法",
                antiPattern="禁止在控制器写业务逻辑",
            )
        ]
        result = run_static_doctor(project, rules, file_exists=lambda rel: rel == "src/Main.java")
        self.assertEqual(result["issues"], [])
        self.assertEqual(result["score"], 100)
        self.assertGreater(result["rootLineCount"], 0)
        self.assertGreater(result["estimatedTokens"], 0)

    def test_missing_paths(self) -> None:
        project = make_project(goldenFiles=[{"path": "src/Gone.java", "purpose": "已删除文件"}])
        rules = [
            make_rule(
                ruleKey="ref-missing",
                title="引用失效路径的规则",
                preferredPattern="请参考 @src/legacy/OldService.java 的实现",
            )
        ]
        result = run_static_doctor(project, rules, file_exists=lambda rel: False)
        golden_issue = next(i for i in result["issues"] if i["type"] == "missing_path" and i["level"] == "error")
        self.assertIn("src/Gone.java", golden_issue["message"])
        ref_issue = next(i for i in result["issues"] if i["type"] == "missing_path" and i["level"] == "warn")
        self.assertEqual(ref_issue["ruleKey"], "ref-missing")
        self.assertIn("@src/legacy/OldService.java", ref_issue["message"])
        self.assertEqual(result["score"], 70)

    def test_budget_line_and_token_warnings(self) -> None:
        project = make_project(rootLineBudget=20)
        rules = [
            make_rule(
                ruleKey="long",
                title="很长描述的规则",
                antiPattern="这是一个很长的反例描述" * 80,
                preferredPattern="这是一个很长的推荐做法描述" * 120,
            )
        ]
        result = run_static_doctor(project, rules, file_exists=lambda rel: True)
        budget_issues = [i for i in result["issues"] if i["type"] == "budget_exceeded"]
        self.assertTrue(any("超出预算" in i["message"] for i in budget_issues))
        self.assertTrue(any("Token" in i["message"] for i in budget_issues))
        self.assertGreater(result["rootLineCount"], 20)
        self.assertGreater(result["estimatedTokens"], 2500)

    def test_duplicate_titles(self) -> None:
        project = make_project(goldenFiles=[])
        rules = [
            make_rule(ruleKey="r1", title="禁止修改历史迁移脚本"),
            make_rule(ruleKey="r2", title="禁止修改历史迁移脚本！"),
            make_rule(ruleKey="r3", title="交付前必须运行验证命令"),
            make_rule(ruleKey="r4", title="交付前必须运行验证命令并说明结果"),
        ]
        result = run_static_doctor(project, rules, file_exists=lambda rel: True)
        dup_issues = [i for i in result["issues"] if i["type"] == "duplicate_rule"]
        self.assertTrue(any("规则标题重复" in i["message"] for i in dup_issues))
        self.assertTrue(any(i.get("ruleKey") == "r4" for i in dup_issues))

    def test_disabled_rules_ignored_and_score_rules(self) -> None:
        project = make_project(goldenFiles=[{"path": "missing.java", "purpose": "不存在"}])
        rules = [
            make_rule(ruleKey="off", title="禁用规则引用", preferredPattern="@nope/x.ts", enabled=False)
        ]
        result = run_static_doctor(project, rules, file_exists=lambda rel: False)
        self.assertEqual([i for i in result["issues"] if i["type"] == "missing_path" and i.get("ruleKey") == "off"], [])
        self.assertEqual(len(result["issues"]), 1)

        self.assertEqual(score_from_issues([]), 100)
        self.assertEqual(
            score_from_issues(
                [
                    {"level": "warn", "type": "duplicate_rule", "message": "", "suggestion": ""},
                    {"level": "info", "type": "conflict", "message": "", "suggestion": ""},
                ]
            ),
            87,
        )
        self.assertEqual(
            score_from_issues(
                [{"level": "error", "type": "missing_path", "message": "", "suggestion": ""}] * 10
            ),
            0,
        )

    def test_ai_rule_fix_plan_and_apply(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        store = ForgeStore(Path(tmp.name) / "forge.db")
        self.addCleanup(store.close)
        project = store.save_project({"name": "Demo", "rootPath": "D:/demo"})
        r1 = store.upsert_rule(
            {
                "projectId": project["id"],
                "ruleKey": "no-refactor",
                "title": "最小改动",
                "antiPattern": "改无关文件",
                "preferredPattern": "只改直接相关文件",
            }
        )
        r2 = store.upsert_rule(
            {
                "projectId": project["id"],
                "ruleKey": "log-persist",
                "title": "变更记录",
                "preferredPattern": "每次改动写变更记录",
            }
        )
        rules = store.list_rules(project["id"])
        issues = [
            {
                "level": "warn",
                "type": "conflict",
                "ruleKey": "no-refactor vs log-persist",
                "message": "规则冲突",
                "suggestion": "补充豁免",
            },
            {"level": "info", "type": "conflict", "message": "提示信息", "suggestion": "无需处理"},
        ]
        gateway = FakeGateway()
        gateway.json_responses = [
            {
                "summary": "补充变更记录豁免",
                "fixes": [
                    {
                        "ruleKey": "no-refactor",
                        "title": "最小改动",
                        "antiPattern": "改无关文件（流程要求的变更记录除外）",
                        "preferredPattern": "只改直接相关文件；变更记录除外",
                        "reason": "与变更记录规则冲突",
                    },
                    {
                        "ruleKey": "unknown-rule",
                        "title": "未知规则",
                        "antiPattern": "",
                        "preferredPattern": "不应写入",
                    },
                ],
            }
        ]
        plan = run_ai_rule_fix(rules, issues, gateway)
        self.assertEqual(plan["summary"], "补充变更记录豁免")
        self.assertEqual(len(plan["fixes"]), 1)
        fix = plan["fixes"][0]
        self.assertEqual(fix["ruleId"], r1["id"])
        self.assertEqual(fix["ruleKey"], "no-refactor")
        self.assertEqual(
            set(fix["changes"]), {"antiPattern", "preferredPattern"}
        )
        self.assertEqual(fix["before"]["antiPattern"], "改无关文件")
        self.assertEqual(fix["reason"], "与变更记录规则冲突")
        self.assertEqual(gateway.calls[0][1], "strong")
        self.assertIn("no-refactor", gateway.calls[0][3])

        applied = apply_rule_fixes(store, plan["fixes"])
        self.assertEqual(applied, 1)
        updated = store.get_rule(r1["id"])
        self.assertEqual(updated["antiPattern"], "改无关文件（流程要求的变更记录除外）")
        self.assertEqual(updated["preferredPattern"], "只改直接相关文件；变更记录除外")
        self.assertEqual(store.get_rule(r2["id"])["preferredPattern"], "每次改动写变更记录")

        # 无可修复问题时不调用模型
        quiet_gateway = FakeGateway()
        none_plan = run_ai_rule_fix(
            rules,
            [{"level": "info", "type": "conflict", "message": "无冲突", "suggestion": "无需处理"}],
            quiet_gateway,
        )
        self.assertEqual(none_plan["fixes"], [])
        self.assertEqual(quiet_gateway.calls, [])


# ----------------------------------------------------------------------
# 交接包与口令
# ----------------------------------------------------------------------
class TestTransfer(unittest.TestCase):
    def test_token_roundtrip_and_wrapping(self) -> None:
        spec = make_spec()
        token = encode_transfer_token(spec)
        self.assertTrue(token.startswith(TOKEN_PREFIX))
        self.assertNotIn("\n", token)
        packet = decode_transfer_token(token)
        self.assertEqual(packet["format"], "cfspec")
        self.assertEqual(packet["version"], 1)
        self.assertEqual(packet["specNo"], spec["specNo"])
        self.assertEqual(packet["title"], spec["title"])
        self.assertEqual(packet["scenario"], spec["scenario"])
        self.assertEqual(packet["rawInput"], spec["rawInput"])
        self.assertEqual(packet["bizChecklistMd"], spec["bizChecklistMd"])
        self.assertEqual(packet["bizPromptMd"], spec["bizPromptMd"])
        self.assertEqual(packet["deltaSpec"], spec["deltaSpec"])
        self.assertEqual(packet["glossaryMappings"], spec["deltaSpec"]["glossaryMappings"])

        wrapped = f"{token[:40]}\n  {token[40:]}\n"
        self.assertEqual(decode_transfer_token(wrapped)["specNo"], spec["specNo"])

    def test_invalid_tokens(self) -> None:
        with self.assertRaises(ValueError) as ctx:
            decode_transfer_token("")
        self.assertIn("CFSPEC1", str(ctx.exception))
        with self.assertRaises(ValueError):
            decode_transfer_token("ABC123")
        with self.assertRaises(ValueError) as ctx:
            decode_transfer_token("CFSPEC1:")
        self.assertIn("为空", str(ctx.exception))
        with self.assertRaises(ValueError):
            decode_transfer_token("CFSPEC1:!!!not-base64!!!")

    def test_file_roundtrip_and_validation(self) -> None:
        spec = make_spec()
        packet = build_transfer_packet(spec)
        text = serialize_packet(packet)
        self.assertIn('"format": "cfspec"', text)
        parsed = parse_transfer_file(text)
        self.assertEqual(parsed, packet)

        with self.assertRaises(ValueError) as ctx:
            parse_transfer_file("not json")
        self.assertIn("不是合法的 JSON", str(ctx.exception))
        with self.assertRaises(ValueError) as ctx:
            parse_transfer_file(json.dumps({"format": "cfspec"}))
        self.assertIn("校验失败", str(ctx.exception))
        with self.assertRaises(ValueError) as ctx:
            parse_transfer_file(json.dumps({**packet, "version": 2}))
        self.assertIn("校验失败", str(ctx.exception))
        with self.assertRaises(ValueError) as ctx:
            parse_transfer_file(json.dumps({**packet, "scenario": "unknown"}))
        self.assertIn("校验失败", str(ctx.exception))


# ----------------------------------------------------------------------
# Schema 校验与 JSON 清洗
# ----------------------------------------------------------------------
class TestSchemas(unittest.TestCase):
    def test_extract_json_text(self) -> None:
        self.assertEqual(extract_json_text('```json\n{"a": 1}\n```'), '{"a": 1}')
        self.assertEqual(extract_json_text('前缀 {"a": 1} 后缀'), '{"a": 1}')
        self.assertEqual(extract_json_text("结果：[1, 2, 3] 完"), "[1, 2, 3]")

    def test_clarify_result_parsing(self) -> None:
        raw = {
            "detectedTerms": [{"rawPhrase": "科室", "matchedTerm": "部门"}],
            "missingRisks": ["生效范围不明确"],
            "questions": [
                {
                    "id": "q1",
                    "question": "导出范围？",
                    "options": [{"key": "A", "label": "当前筛选"}, {"key": "B", "label": "全部"}],
                    "defaultSuggestion": "A",
                }
            ],
        }
        parsed = parse_clarify_result(raw)
        self.assertEqual(parsed["questions"][0]["category"], "通用")
        self.assertFalse(parsed["questions"][0]["multiSelect"])
        self.assertEqual(parsed["detectedTerms"][0]["note"], "")

        with self.assertRaises(SchemaError):
            parse_clarify_result({"questions": []})
        with self.assertRaises(SchemaError):
            parse_clarify_result(
                {"questions": [{"id": "q1", "question": "x", "options": [{"key": "A", "label": "a"}]}]}
            )

    def test_spec_compiler_and_delta_spec(self) -> None:
        parsed = parse_spec_compiler_output(
            {"title": "导出", "bizChecklistMd": "md", "bizPromptMd": "prompt", "deltaSpec": {"summary": "s"}}
        )
        self.assertEqual(parsed["deltaSpec"]["summary"], "s")
        self.assertEqual(parsed["deltaSpec"]["functionalChanges"], [])
        self.assertEqual(parse_delta_spec({})["acceptanceCriteria"], [])
        with self.assertRaises(SchemaError):
            parse_spec_compiler_output({"title": "", "deltaSpec": {}})
        with self.assertRaises(SchemaError):
            parse_spec_compiler_output({"title": "x"})
        with self.assertRaises(SchemaError):
            parse_spec_compiler_output({"title": "x", "deltaSpec": {"functionalChanges": [{"item": 1}]}})

    def test_lesson_and_conflict_and_glossary(self) -> None:
        out = parse_lesson_output(
            {
                "ruleKey": "  No_Group_Concat!  ",
                "title": "禁用 GROUP_CONCAT",
                "category": "??",
                "severity": "unknown",
                "enforcement": "nope",
                "antiPattern": "bad",
                "preferredPattern": "good",
            }
        )
        self.assertEqual(out["ruleKey"], "no-group-concat")
        self.assertEqual(out["category"], "general")
        self.assertEqual(out["severity"], "must")
        self.assertEqual(out["enforcement"], "prompt")
        self.assertEqual(out["scopeGlobs"], ["**/*"])

        conflict = parse_doctor_ai_conflict(
            {"conflicts": [{"ruleKeys": ["a", "b"], "reason": "r", "suggestion": "s"}]}
        )
        self.assertEqual(conflict["conflicts"][0]["ruleKeys"], ("a", "b"))
        with self.assertRaises(SchemaError):
            parse_doctor_ai_conflict({"conflicts": [{"ruleKeys": ["a"]}]})

        fix = parse_doctor_ai_fix(
            {
                "summary": "说明",
                "fixes": [
                    {
                        "ruleKey": "k",
                        "title": "标题",
                        "antiPattern": "",
                        "preferredPattern": "推荐做法",
                        "reason": "原因",
                    }
                ],
            }
        )
        self.assertEqual(fix["summary"], "说明")
        self.assertNotIn("scopeGlobs", fix["fixes"][0])
        with self.assertRaises(SchemaError):
            parse_doctor_ai_fix({"fixes": [{"ruleKey": "k", "title": "t", "preferredPattern": "p"}]})
        with self.assertRaises(SchemaError):
            parse_doctor_ai_fix(
                {"fixes": [{"ruleKey": "k", "title": "t", "antiPattern": "", "preferredPattern": " "}]}
            )

        items = parse_glossary_import([{"bizTerm": "部门"}, {"bizTerm": "工单", "aliases": ["单据"]}])
        self.assertEqual(items[0]["aliases"], [])
        self.assertEqual(items[1]["aliases"], ["单据"])
        with self.assertRaises(SchemaError):
            parse_glossary_import({"entries": []})
        with self.assertRaises(SchemaError):
            parse_glossary_import([{"bizTerm": ""}])

    def test_transfer_packet_parser_defaults(self) -> None:
        packet = parse_transfer_packet(
            {"format": "cfspec", "version": 1, "specNo": "REQ-1", "title": "t", "scenario": "acceptance", "deltaSpec": {}}
        )
        self.assertEqual(packet["exportedAt"], "")
        self.assertEqual(packet["glossaryMappings"], [])


# ----------------------------------------------------------------------
# 业务引擎（假模型网关）
# ----------------------------------------------------------------------
class TestBizEngine(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.store = ForgeStore(self.base / "forge.db")
        self.gateway = FakeGateway()
        self.engine = BizEngine(self.store, self.gateway)

    def tearDown(self) -> None:
        self.store.close()
        self.tmp.cleanup()

    def _clarify_json(self):
        return {
            "detectedTerms": [],
            "missingRisks": ["导出范围未明确"],
            "questions": [
                {
                    "id": "q1",
                    "category": "范围边界",
                    "question": "导出哪些数据？",
                    "multiSelect": False,
                    "options": [{"key": "A", "label": "当前筛选条件"}, {"key": "B", "label": "全部"}],
                    "defaultSuggestion": "A",
                },
                {
                    "id": "q1",
                    "category": "交互",
                    "question": "重复点击如何处理？",
                    "multiSelect": True,
                    "options": [{"key": "A", "label": "防抖"}, {"key": "B", "label": "置灰"}],
                },
            ],
        }

    def _compiler_json(self):
        return {
            "title": "订单列表按筛选导出",
            "bizChecklistMd": "| 项 | 结论 |",
            "bizPromptMd": "## 专业提示词",
            "deltaSpec": make_spec()["deltaSpec"],
        }

    def test_clarify_compile_confirm_assemble_flow(self) -> None:
        self.store.upsert_glossary({"bizTerm": "部门", "aliases": ["科室"], "definition": "组织单元"})
        self.gateway.json_responses = [self._clarify_json(), self._compiler_json()]
        with self.assertRaises(ValueError) as ctx:
            self.engine.clarify(None, "feature_mod", "   ")
        self.assertIn("请输入业务口语需求", str(ctx.exception))
        with self.assertRaises(ValueError) as ctx:
            self.engine.clarify(None, "feature_mod", "加个")
        self.assertIn("太短", str(ctx.exception))

        clarified = self.engine.clarify(None, "feature_mod", "列表页加个导出按钮，要按部门过滤")
        self.assertEqual([q["id"] for q in clarified["result"]["questions"]], ["q1", "q2"])
        spec = self.store.get_spec(clarified["specId"])
        self.assertEqual(spec["status"], "draft")
        self.assertTrue(spec["specNo"].startswith("DRAFT-"))
        self.assertEqual(len(spec["matchedGlossary"]), 1)

        # 草稿无法定稿 / 装配
        with self.assertRaises(ValueError):
            self.engine.confirm_spec(spec["id"])

        compiled = self.engine.compile_spec(
            spec["id"],
            {"q1": ["A"], "q2": ["A", "B"]},
            {"q1": "注意性能"},
        )
        self.assertEqual(compiled["status"], "clarified")
        self.assertEqual(compiled["title"], "订单列表按筛选导出")
        self.assertEqual(compiled["clarifyAnswers"], {"q1": ["A"], "q2": ["A", "B"]})
        self.assertEqual(compiled["customNotes"], {"q1": "注意性能"})
        self.assertEqual(compiled["deltaSpec"]["summary"], "列表页新增按当前筛选条件导出")

        confirmed = self.engine.confirm_spec(spec["id"])
        self.assertEqual(confirmed["status"], "confirmed")
        self.assertTrue(confirmed["specNo"].startswith("REQ-"))
        self.assertEqual(self.engine.confirm_spec(spec["id"])["specNo"], confirmed["specNo"])

        # 目标仓库不存在时装配失败
        with self.assertRaises(ValueError):
            self.engine.assemble_dev_prompt(spec["id"], 999)

        repo_dir = self.base / "repo"
        repo_dir.mkdir()
        project = self.store.save_project({"name": "Demo", "rootPath": str(repo_dir)})
        self.store.upsert_rule(
            {
                "projectId": project["id"],
                "ruleKey": "r1",
                "title": "规则一",
                "preferredPattern": "推荐做法一",
            }
        )
        result = self.engine.assemble_dev_prompt(spec["id"], project["id"])
        self.assertIn("研发提示词正文", result["devPromptMd"])
        self.assertEqual(result["specNo"], confirmed["specNo"])
        self.assertEqual(result["projectCode"], project["projectCode"])
        self.assertEqual(self.store.get_spec(spec["id"])["devPromptMd"], result["devPromptMd"])
        # 校验传给模型的 user prompt 包含已启用规则
        stream_call = self.gateway.calls[-1]
        self.assertIn("规则一", stream_call[2][1]["content"])

        task_path = self.engine.write_task_file(spec["id"], project["id"])
        self.assertTrue(task_path.endswith(f".contextforge{os.sep}tasks{os.sep}{confirmed['specNo']}.md"))
        self.assertEqual(Path(task_path).read_text(encoding="utf-8"), result["devPromptMd"])

        token = self.engine.export_token(spec["id"])
        filename, file_text = self.engine.export_transfer_file(spec["id"])
        self.assertEqual(filename, f"{confirmed['specNo']}.cfspec.json")
        self.assertIn('"format": "cfspec"', file_text)

        # 导入口令：同单号自动加 -IMP2 后缀
        imported = self.engine.import_transfer("token", token)
        self.assertEqual(imported["status"], "confirmed")
        self.assertEqual(imported["specNo"], f"{confirmed['specNo']}-IMP2")
        self.assertEqual(imported["deltaSpec"], confirmed["deltaSpec"])
        imported_file = self.engine.import_transfer("file", file_text)
        self.assertEqual(imported_file["specNo"], f"{confirmed['specNo']}-IMP3")
        with self.assertRaises(ValueError):
            self.engine.import_transfer("token", "  ")
        with self.assertRaises(ValueError) as ctx:
            self.engine.import_transfer("file", str(self.base / "missing.json"))
        self.assertIn("交接文件不存在", str(ctx.exception))

    def test_extract_lesson_and_warnings(self) -> None:
        repo_dir = self.base / "repo"
        repo_dir.mkdir()
        project = self.store.save_project({"name": "Demo", "rootPath": str(repo_dir)})
        self.gateway.json_responses = [
            {
                "ruleKey": "dm-no-group-concat",
                "title": "达梦禁用 GROUP_CONCAT",
                "category": "db",
                "scopeGlobs": ["**/sql/**"],
                "severity": "must",
                "enforcement": "hook",
                "antiPattern": "使用 GROUP_CONCAT",
                "preferredPattern": "",
                "hookPattern": "GROUP_CONCAT",
            }
        ]
        draft = self.engine.extract_lesson(project["id"], "AI 又写了 GROUP_CONCAT，应该用 LISTAGG")
        self.assertEqual(draft["ruleKey"], "dm-no-group-concat")
        self.assertEqual(draft["source"], "lesson")
        self.assertEqual(draft["preferredPattern"], "AI 又写了 GROUP_CONCAT，应该用 LISTAGG")
        self.assertEqual(draft["enforcement"], "hook")
        with self.assertRaises(ValueError):
            self.engine.extract_lesson(project["id"], "  ")

        # 导出草稿单应被拒绝
        draft_spec = self.store.create_spec(
            {"specNo": "DRAFT-x", "title": "草稿", "scenario": "acceptance", "rawInput": "口语需求"}
        )
        with self.assertRaises(ValueError) as ctx:
            self.engine.export_token(draft_spec["id"])
        self.assertIn("尚未编译完成", str(ctx.exception))
        with self.assertRaises(ValueError) as ctx:
            self.engine.write_task_file(draft_spec["id"], project["id"])
        self.assertIn("请先装配", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
