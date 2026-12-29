"""SQLite 存储与 DAO（对应原 ContextForge Desktop 的 db/ 目录与 settings-service）。"""

from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from niuma.modules.forge.constants import DEFAULT_MCP_PORT, DEFAULT_SETTINGS
from niuma.modules.forge.schemas import SchemaError, empty_delta_spec, parse_delta_spec, parse_glossary_import
from niuma.paths import app_data_dir
from niuma.services.shared_config import (
    SharedConfigStore,
    get_shared_config,
    pick_forge_profile,
)

UNSET = object()

EMPTY_STACK: Dict[str, List[str]] = {
    "languages": [],
    "frameworks": [],
    "databases": [],
    "buildTools": [],
}

MIGRATIONS: List[Dict[str, Any]] = [
    {
        "version": 1,
        "name": "init-contextforge-schema",
        "sql": """
CREATE TABLE IF NOT EXISTS ctx_settings (
  key TEXT PRIMARY KEY,
  value_json TEXT NOT NULL,
  updated_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS ctx_project (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  project_code TEXT NOT NULL UNIQUE,
  name TEXT NOT NULL,
  root_path TEXT NOT NULL,
  tech_stack_json TEXT NOT NULL DEFAULT '{}',
  verify_cmds_json TEXT NOT NULL DEFAULT '[]',
  golden_files_json TEXT NOT NULL DEFAULT '[]',
  root_line_budget INTEGER NOT NULL DEFAULT 120,
  local_only_default INTEGER NOT NULL DEFAULT 1,
  last_scanned_at TEXT,
  created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
  updated_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS ctx_rule_card (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  project_id INTEGER NOT NULL,
  rule_key TEXT NOT NULL,
  title TEXT NOT NULL,
  category TEXT NOT NULL DEFAULT 'general',
  scope_globs_json TEXT NOT NULL DEFAULT '["**/*"]',
  severity TEXT NOT NULL DEFAULT 'must',
  enforcement TEXT NOT NULL DEFAULT 'prompt',
  anti_pattern TEXT NOT NULL DEFAULT '',
  preferred_pattern TEXT NOT NULL,
  verify_cmd TEXT DEFAULT '',
  hook_pattern TEXT DEFAULT '',
  source TEXT NOT NULL DEFAULT 'manual',
  enabled INTEGER NOT NULL DEFAULT 1,
  sort_order INTEGER NOT NULL DEFAULT 100,
  created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
  updated_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
  UNIQUE(project_id, rule_key),
  FOREIGN KEY (project_id) REFERENCES ctx_project(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS ctx_glossary (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  project_id INTEGER,
  biz_term TEXT NOT NULL,
  aliases_json TEXT NOT NULL DEFAULT '[]',
  definition TEXT NOT NULL,
  code_mapping TEXT NOT NULL DEFAULT '',
  boundary_notes TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
  updated_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
  FOREIGN KEY (project_id) REFERENCES ctx_project(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS ctx_biz_spec (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  spec_no TEXT NOT NULL UNIQUE,
  project_id INTEGER,
  title TEXT NOT NULL,
  scenario TEXT NOT NULL,
  raw_input TEXT NOT NULL,
  matched_glossary_json TEXT NOT NULL DEFAULT '[]',
  clarify_questions_json TEXT NOT NULL DEFAULT '[]',
  clarify_answers_json TEXT NOT NULL DEFAULT '{}',
  biz_checklist_md TEXT NOT NULL DEFAULT '',
  delta_spec_json TEXT NOT NULL DEFAULT '{}',
  biz_prompt_md TEXT NOT NULL DEFAULT '',
  dev_prompt_md TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'draft',
  created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
  updated_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
  FOREIGN KEY (project_id) REFERENCES ctx_project(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS ctx_audit_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  project_id INTEGER NOT NULL,
  score INTEGER NOT NULL DEFAULT 100,
  root_line_count INTEGER NOT NULL DEFAULT 0,
  issues_json TEXT NOT NULL DEFAULT '[]',
  created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
  FOREIGN KEY (project_id) REFERENCES ctx_project(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_rule_project ON ctx_rule_card(project_id, enabled);
CREATE INDEX IF NOT EXISTS idx_glossary_project ON ctx_glossary(project_id);
CREATE INDEX IF NOT EXISTS idx_spec_status ON ctx_biz_spec(status, updated_at);
CREATE INDEX IF NOT EXISTS idx_audit_project ON ctx_audit_log(project_id, created_at);
""",
    }
]

_SELECT_PROJECT = """
  SELECT p.*,
    (SELECT a.score FROM ctx_audit_log a WHERE a.project_id = p.id ORDER BY a.id DESC LIMIT 1) AS last_audit_score,
    (SELECT a.created_at FROM ctx_audit_log a WHERE a.project_id = p.id ORDER BY a.id DESC LIMIT 1) AS last_audit_at
  FROM ctx_project p
"""


def _legacy_contextforge_db() -> Optional[Path]:
    """独立版 ContextForge Desktop（Electron）的数据库位置。"""
    candidates: List[Path] = []
    appdata = os.environ.get("APPDATA")
    if appdata:
        candidates.append(Path(appdata) / "context-forge-desktop" / "context-forge.db")
    candidates.append(
        Path.home() / "AppData" / "Roaming" / "context-forge-desktop" / "context-forge.db"
    )
    for candidate in candidates:
        if candidate.exists():
            return candidate
    return None


def forge_data_dir() -> Path:
    path = app_data_dir() / "forge"
    path.mkdir(parents=True, exist_ok=True)
    return path


def default_db_path() -> Path:
    """提示词工坊数据库路径；首次运行时若存在独立版数据则自动复制迁移。"""
    target = forge_data_dir() / "forge.db"
    if not target.exists():
        legacy = _legacy_contextforge_db()
        if legacy is not None:
            try:
                shutil.copy2(legacy, target)
            except OSError:
                pass
    return target


def _parse_json(text: Optional[str], fallback: Any) -> Any:
    if not text:
        return fallback
    try:
        return json.loads(text)
    except (ValueError, TypeError):
        return fallback


def _slugify_code(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.strip().lower()).strip("-")
    return s or "project"


class ForgeStore:
    """线程安全的 SQLite 存储（工作线程与 UI 线程共用同一连接）。"""

    def __init__(
        self,
        db_path: Optional[Path | str] = None,
        shared_config: Optional[SharedConfigStore] = None,
    ) -> None:
        self._lock = threading.RLock()
        explicit_path = db_path is not None
        if db_path is None:
            db_path = default_db_path()
        self.db_path = str(db_path)
        if shared_config is not None:
            self.shared_config = shared_config
        elif explicit_path and self.db_path != ":memory:":
            # 测试 / 临时库：公共配置与数据库放在同一目录，避免污染真实配置
            self.shared_config = SharedConfigStore(
                base_dir=Path(self.db_path).resolve().parent
            )
        else:
            self.shared_config = get_shared_config()
        if self.db_path != ":memory:":
            parent = Path(self.db_path).parent
            if str(parent):
                parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA foreign_keys = ON")
            if self.db_path != ":memory:":
                try:
                    self._conn.execute("PRAGMA journal_mode = WAL")
                except sqlite3.Error:
                    pass
            self._run_migrations()
        self._migrate_api_key_to_shared()

    def _migrate_api_key_to_shared(self) -> None:
        """公共配置首次创建时，把旧 forge.db 里的 API Key 迁移过去。"""
        if self.shared_config.path.exists():
            return
        profile = pick_forge_profile(self._raw_settings().get("llm"))
        api_key = str(profile.get("apiKey") or "").strip()
        if not api_key:
            return
        self.shared_config.section("ai")["api_key"] = api_key
        try:
            self.shared_config.save()
        except OSError:
            pass

    # ------------------------------------------------------------------
    # 基础
    # ------------------------------------------------------------------
    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except sqlite3.Error:
                pass

    def _run_migrations(self) -> int:
        current = int(self._conn.execute("PRAGMA user_version").fetchone()[0] or 0)
        applied = 0
        for migration in MIGRATIONS:
            if migration["version"] <= current:
                continue
            self._conn.executescript(migration["sql"])
            self._conn.execute(f"PRAGMA user_version = {int(migration['version'])}")
            self._conn.commit()
            applied += 1
        return applied

    def user_version(self) -> int:
        with self._lock:
            return int(self._conn.execute("PRAGMA user_version").fetchone()[0] or 0)

    def journal_mode(self) -> str:
        with self._lock:
            return str(self._conn.execute("PRAGMA journal_mode").fetchone()[0])

    def table_names(self) -> List[str]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name LIKE 'ctx_%' ORDER BY name"
            ).fetchall()
        return [row["name"] for row in rows]

    # ------------------------------------------------------------------
    # 项目
    # ------------------------------------------------------------------
    @staticmethod
    def _map_project(row: sqlite3.Row) -> Dict[str, Any]:
        keys = row.keys()
        stack = _parse_json(row["tech_stack_json"], {})
        if not isinstance(stack, dict):
            stack = {}
        return {
            "id": row["id"],
            "projectCode": row["project_code"],
            "name": row["name"],
            "rootPath": row["root_path"],
            "techStack": {
                "languages": stack.get("languages") or [],
                "frameworks": stack.get("frameworks") or [],
                "databases": stack.get("databases") or [],
                "buildTools": stack.get("buildTools") or [],
            },
            "verifyCmds": _parse_json(row["verify_cmds_json"], []),
            "goldenFiles": _parse_json(row["golden_files_json"], []),
            "rootLineBudget": row["root_line_budget"],
            "localOnlyDefault": row["local_only_default"] == 1,
            "lastScannedAt": row["last_scanned_at"],
            "lastAuditScore": row["last_audit_score"] if "last_audit_score" in keys else None,
            "lastAuditAt": row["last_audit_at"] if "last_audit_at" in keys else None,
            "createdAt": row["created_at"],
            "updatedAt": row["updated_at"],
        }

    def list_projects(self) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(f"{_SELECT_PROJECT} ORDER BY p.id DESC").fetchall()
        return [self._map_project(row) for row in rows]

    def get_project(self, project_id: int) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(f"{_SELECT_PROJECT} WHERE p.id = ?", (project_id,)).fetchone()
        return self._map_project(row) if row else None

    def get_project_by_code(self, code: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(f"{_SELECT_PROJECT} WHERE p.project_code = ?", (code,)).fetchone()
        return self._map_project(row) if row else None

    def _generate_unique_code(self, base: str) -> str:
        root = _slugify_code(base)
        candidate = root
        n = 2
        while self._conn.execute(
            "SELECT 1 FROM ctx_project WHERE project_code = ?", (candidate,)
        ).fetchone():
            candidate = f"{root}-{n}"
            n += 1
        return candidate

    def save_project(self, data: Dict[str, Any]) -> Dict[str, Any]:
        name = (data.get("name") or "").strip()
        root_path = (data.get("rootPath") or "").strip()
        if not name:
            raise ValueError("项目名称不能为空")
        if not root_path:
            raise ValueError("仓库路径不能为空")
        with self._lock:
            pid = data.get("id")
            if pid:
                existing = self.get_project(pid)
                if existing is None:
                    raise ValueError("项目不存在")
                code = (data.get("projectCode") or "").strip() or existing["projectCode"]
                if code != existing["projectCode"]:
                    clash = self.get_project_by_code(code)
                    if clash is not None and clash["id"] != existing["id"]:
                        raise ValueError(f"项目编码已存在：{code}")
                stack = data["techStack"] if data.get("techStack") is not None else existing["techStack"]
                verify_cmds = (
                    data["verifyCmds"] if data.get("verifyCmds") is not None else existing["verifyCmds"]
                )
                golden_files = (
                    data["goldenFiles"]
                    if data.get("goldenFiles") is not None
                    else existing["goldenFiles"]
                )
                budget = (
                    data["rootLineBudget"]
                    if data.get("rootLineBudget") is not None
                    else existing["rootLineBudget"]
                )
                local_only = (
                    data["localOnlyDefault"]
                    if data.get("localOnlyDefault") is not None
                    else existing["localOnlyDefault"]
                )
                last_scanned = (
                    data["lastScannedAt"]
                    if "lastScannedAt" in data
                    else existing.get("lastScannedAt")
                )
                self._conn.execute(
                    """UPDATE ctx_project SET
                        project_code = ?, name = ?, root_path = ?, tech_stack_json = ?,
                        verify_cmds_json = ?, golden_files_json = ?, root_line_budget = ?,
                        local_only_default = ?, last_scanned_at = ?,
                        updated_at = datetime('now', 'localtime')
                       WHERE id = ?""",
                    (
                        code,
                        name,
                        root_path,
                        json.dumps(stack, ensure_ascii=False),
                        json.dumps(verify_cmds, ensure_ascii=False),
                        json.dumps(golden_files, ensure_ascii=False),
                        int(budget),
                        1 if local_only else 0,
                        last_scanned,
                        pid,
                    ),
                )
                self._conn.commit()
                return self.get_project(pid)  # type: ignore[return-value]

            code = (data.get("projectCode") or "").strip() or self._generate_unique_code(name)
            if self.get_project_by_code(code) is not None:
                raise ValueError(f"项目编码已存在：{code}")
            stack = data.get("techStack") if data.get("techStack") is not None else dict(EMPTY_STACK)
            verify_cmds = data.get("verifyCmds") if data.get("verifyCmds") is not None else []
            golden_files = data.get("goldenFiles") if data.get("goldenFiles") is not None else []
            budget = data["rootLineBudget"] if data.get("rootLineBudget") is not None else 120
            local_only = data["localOnlyDefault"] if data.get("localOnlyDefault") is not None else True
            cur = self._conn.execute(
                """INSERT INTO ctx_project
                    (project_code, name, root_path, tech_stack_json, verify_cmds_json,
                     golden_files_json, root_line_budget, local_only_default, last_scanned_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    code,
                    name,
                    root_path,
                    json.dumps(stack, ensure_ascii=False),
                    json.dumps(verify_cmds, ensure_ascii=False),
                    json.dumps(golden_files, ensure_ascii=False),
                    int(budget),
                    1 if local_only else 0,
                    data.get("lastScannedAt"),
                ),
            )
            self._conn.commit()
            return self.get_project(int(cur.lastrowid))  # type: ignore[return-value]

    def delete_project(self, project_id: int) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM ctx_project WHERE id = ?", (project_id,))
            self._conn.commit()
            return cur.rowcount > 0

    # ------------------------------------------------------------------
    # 规则卡片
    # ------------------------------------------------------------------
    @staticmethod
    def _map_rule(row: sqlite3.Row) -> Dict[str, Any]:
        globs = _parse_json(row["scope_globs_json"], ["**/*"])
        if not isinstance(globs, list) or not globs:
            globs = ["**/*"]
        return {
            "id": row["id"],
            "projectId": row["project_id"],
            "ruleKey": row["rule_key"],
            "title": row["title"],
            "category": row["category"],
            "scopeGlobs": globs,
            "severity": row["severity"],
            "enforcement": row["enforcement"],
            "antiPattern": row["anti_pattern"],
            "preferredPattern": row["preferred_pattern"],
            "verifyCmd": row["verify_cmd"] or "",
            "hookPattern": row["hook_pattern"] or "",
            "source": row["source"],
            "enabled": row["enabled"] == 1,
            "sortOrder": row["sort_order"],
            "createdAt": row["created_at"],
            "updatedAt": row["updated_at"],
        }

    def list_rules(self, project_id: int) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM ctx_rule_card WHERE project_id = ? ORDER BY sort_order ASC, id ASC",
                (project_id,),
            ).fetchall()
        return [self._map_rule(row) for row in rows]

    def get_rule(self, rule_id: int) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute("SELECT * FROM ctx_rule_card WHERE id = ?", (rule_id,)).fetchone()
        return self._map_rule(row) if row else None

    def upsert_rule(self, data: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            current: Optional[Dict[str, Any]] = None
            if data.get("id"):
                current = self.get_rule(int(data["id"]))
                if current is None:
                    raise ValueError("规则不存在")
            elif data.get("ruleKey"):
                if data.get("projectId") is None:
                    raise ValueError("缺少项目标识")
                row = self._conn.execute(
                    "SELECT * FROM ctx_rule_card WHERE project_id = ? AND rule_key = ?",
                    (int(data["projectId"]), data["ruleKey"]),
                ).fetchone()
                if row:
                    current = self._map_rule(row)

            def pick(key: str, default: Any) -> Any:
                if key in data and data[key] is not None:
                    return data[key]
                if current is not None and current.get(key) is not None:
                    return current[key]
                return default

            project_id = data.get("projectId")
            if project_id is None and current is not None:
                project_id = current["projectId"]
            merged = {
                "projectId": project_id,
                "ruleKey": pick("ruleKey", ""),
                "title": pick("title", ""),
                "category": pick("category", "general"),
                "scopeGlobs": pick("scopeGlobs", ["**/*"]),
                "severity": pick("severity", "must"),
                "enforcement": pick("enforcement", "prompt"),
                "antiPattern": pick("antiPattern", ""),
                "preferredPattern": pick("preferredPattern", ""),
                "verifyCmd": pick("verifyCmd", ""),
                "hookPattern": pick("hookPattern", ""),
                "source": pick("source", "manual"),
                "enabled": pick("enabled", True),
                "sortOrder": pick("sortOrder", 100),
            }
            if not str(merged["title"]).strip():
                raise ValueError("规则标题不能为空")
            if not str(merged["preferredPattern"]).strip():
                raise ValueError("推荐做法（preferredPattern）不能为空")
            if not str(merged["ruleKey"]).strip():
                raise ValueError("规则键（ruleKey）不能为空")
            globs = [g.strip() for g in merged["scopeGlobs"] if isinstance(g, str) and g.strip()]
            if not globs:
                globs = ["**/*"]

            if current is not None:
                self._conn.execute(
                    """UPDATE ctx_rule_card SET
                        rule_key = ?, title = ?, category = ?, scope_globs_json = ?, severity = ?,
                        enforcement = ?, anti_pattern = ?, preferred_pattern = ?, verify_cmd = ?,
                        hook_pattern = ?, source = ?, enabled = ?, sort_order = ?,
                        updated_at = datetime('now', 'localtime')
                       WHERE id = ?""",
                    (
                        merged["ruleKey"],
                        merged["title"],
                        merged["category"],
                        json.dumps(globs, ensure_ascii=False),
                        merged["severity"],
                        merged["enforcement"],
                        merged["antiPattern"],
                        merged["preferredPattern"],
                        merged["verifyCmd"],
                        merged["hookPattern"],
                        merged["source"],
                        1 if merged["enabled"] else 0,
                        int(merged["sortOrder"]),
                        current["id"],
                    ),
                )
                self._conn.commit()
                return self.get_rule(current["id"])  # type: ignore[return-value]

            if merged["projectId"] is None:
                raise ValueError("缺少项目标识")
            cur = self._conn.execute(
                """INSERT INTO ctx_rule_card
                    (project_id, rule_key, title, category, scope_globs_json, severity,
                     enforcement, anti_pattern, preferred_pattern, verify_cmd, hook_pattern,
                     source, enabled, sort_order)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    int(merged["projectId"]),
                    merged["ruleKey"],
                    merged["title"],
                    merged["category"],
                    json.dumps(globs, ensure_ascii=False),
                    merged["severity"],
                    merged["enforcement"],
                    merged["antiPattern"],
                    merged["preferredPattern"],
                    merged["verifyCmd"],
                    merged["hookPattern"],
                    merged["source"],
                    1 if merged["enabled"] else 0,
                    int(merged["sortOrder"]),
                ),
            )
            self._conn.commit()
            return self.get_rule(int(cur.lastrowid))  # type: ignore[return-value]

    def delete_rule(self, rule_id: int) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM ctx_rule_card WHERE id = ?", (rule_id,))
            self._conn.commit()
            return cur.rowcount > 0

    def transfer_rule(
        self,
        rule_id: int,
        target_project_id: int,
        mode: str = "copy",
        overwrite: bool = False,
    ) -> Dict[str, Any]:
        """把规则卡片复制或迁移到另一个项目。

        mode: ``copy`` 保留源项目规则；``move`` 从源项目移除该规则。
        目标项目已存在相同 ruleKey 时，``overwrite=True`` 覆盖目标规则，否则抛出 ValueError。
        """
        if mode not in ("copy", "move"):
            raise ValueError(f"不支持的迁移方式：{mode}")
        with self._lock:
            rule = self.get_rule(int(rule_id))
            if rule is None:
                raise ValueError("规则不存在")
            target_id = int(target_project_id)
            if self.get_project(target_id) is None:
                raise ValueError("目标项目不存在")
            if target_id == int(rule["projectId"]):
                raise ValueError("目标项目不能与当前项目相同")
            existing_row = self._conn.execute(
                "SELECT id FROM ctx_rule_card WHERE project_id = ? AND rule_key = ?",
                (target_id, rule["ruleKey"]),
            ).fetchone()
            if existing_row is not None and not overwrite:
                raise ValueError(f"目标项目已存在相同规则键：{rule['ruleKey']}")
            try:
                if existing_row is not None:
                    # 目标项目已有同键规则：覆盖内容并保留目标规则 ID
                    self._conn.execute(
                        """UPDATE ctx_rule_card SET
                            title = ?, category = ?, scope_globs_json = ?, severity = ?,
                            enforcement = ?, anti_pattern = ?, preferred_pattern = ?, verify_cmd = ?,
                            hook_pattern = ?, source = ?, enabled = ?, sort_order = ?,
                            updated_at = datetime('now', 'localtime')
                           WHERE id = ?""",
                        (
                            rule["title"],
                            rule["category"],
                            json.dumps(rule["scopeGlobs"], ensure_ascii=False),
                            rule["severity"],
                            rule["enforcement"],
                            rule["antiPattern"],
                            rule["preferredPattern"],
                            rule["verifyCmd"],
                            rule["hookPattern"],
                            rule["source"],
                            1 if rule["enabled"] else 0,
                            int(rule["sortOrder"]),
                            int(existing_row["id"]),
                        ),
                    )
                    result_id = int(existing_row["id"])
                else:
                    cur = self._conn.execute(
                        """INSERT INTO ctx_rule_card
                            (project_id, rule_key, title, category, scope_globs_json, severity,
                             enforcement, anti_pattern, preferred_pattern, verify_cmd, hook_pattern,
                             source, enabled, sort_order)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (
                            target_id,
                            rule["ruleKey"],
                            rule["title"],
                            rule["category"],
                            json.dumps(rule["scopeGlobs"], ensure_ascii=False),
                            rule["severity"],
                            rule["enforcement"],
                            rule["antiPattern"],
                            rule["preferredPattern"],
                            rule["verifyCmd"],
                            rule["hookPattern"],
                            rule["source"],
                            1 if rule["enabled"] else 0,
                            int(rule["sortOrder"]),
                        ),
                    )
                    result_id = int(cur.lastrowid)
                if mode == "move":
                    self._conn.execute("DELETE FROM ctx_rule_card WHERE id = ?", (rule["id"],))
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
            return self.get_rule(result_id)  # type: ignore[return-value]

    # ------------------------------------------------------------------
    # 业务词典
    # ------------------------------------------------------------------
    @staticmethod
    def _map_glossary(row: sqlite3.Row) -> Dict[str, Any]:
        raw_aliases = _parse_json(row["aliases_json"], [])
        aliases = [x for x in raw_aliases if isinstance(x, str)] if isinstance(raw_aliases, list) else []
        return {
            "id": row["id"],
            "projectId": row["project_id"],
            "bizTerm": row["biz_term"],
            "aliases": aliases,
            "definition": row["definition"],
            "codeMapping": row["code_mapping"],
            "boundaryNotes": row["boundary_notes"],
            "createdAt": row["created_at"],
            "updatedAt": row["updated_at"],
        }

    def list_glossary(self, project_id: Any = UNSET) -> List[Dict[str, Any]]:
        """project_id: UNSET = 全部；None = 仅全局；number = 全局 + 该项目。"""
        with self._lock:
            if project_id is UNSET:
                rows = self._conn.execute(
                    "SELECT * FROM ctx_glossary ORDER BY project_id IS NOT NULL, biz_term ASC"
                ).fetchall()
            elif project_id is None:
                rows = self._conn.execute(
                    "SELECT * FROM ctx_glossary WHERE project_id IS NULL ORDER BY biz_term ASC"
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM ctx_glossary WHERE project_id IS NULL OR project_id = ? "
                    "ORDER BY project_id IS NOT NULL, biz_term ASC",
                    (int(project_id),),
                ).fetchall()
        return [self._map_glossary(row) for row in rows]

    def get_glossary(self, glossary_id: int) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM ctx_glossary WHERE id = ?", (glossary_id,)
            ).fetchone()
        return self._map_glossary(row) if row else None

    def upsert_glossary(self, data: Dict[str, Any]) -> Dict[str, Any]:
        biz_term = (data.get("bizTerm") or "").strip()
        if not biz_term:
            raise ValueError("业务术语不能为空")
        with self._lock:
            existing: Optional[Dict[str, Any]] = None
            if data.get("id"):
                existing = self.get_glossary(int(data["id"]))
                if existing is None:
                    raise ValueError("词条不存在")

            if "projectId" in data:
                project_id = data["projectId"]
            else:
                project_id = existing["projectId"] if existing else None

            def pick(key: str, default: Any) -> Any:
                if key in data and data[key] is not None:
                    return data[key]
                if existing is not None:
                    return existing.get(key, default)
                return default

            aliases_raw = pick("aliases", [])
            aliases = [a.strip() for a in aliases_raw if isinstance(a, str) and a.strip()]
            definition = pick("definition", "")
            code_mapping = pick("codeMapping", "")
            boundary_notes = pick("boundaryNotes", "")

            if existing is not None:
                self._conn.execute(
                    """UPDATE ctx_glossary SET project_id = ?, biz_term = ?, aliases_json = ?,
                        definition = ?, code_mapping = ?, boundary_notes = ?,
                        updated_at = datetime('now', 'localtime')
                       WHERE id = ?""",
                    (
                        project_id,
                        biz_term,
                        json.dumps(aliases, ensure_ascii=False),
                        definition,
                        code_mapping,
                        boundary_notes,
                        existing["id"],
                    ),
                )
                self._conn.commit()
                return self.get_glossary(existing["id"])  # type: ignore[return-value]

            cur = self._conn.execute(
                """INSERT INTO ctx_glossary
                    (project_id, biz_term, aliases_json, definition, code_mapping, boundary_notes)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (
                    project_id,
                    biz_term,
                    json.dumps(aliases, ensure_ascii=False),
                    definition,
                    code_mapping,
                    boundary_notes,
                ),
            )
            self._conn.commit()
            return self.get_glossary(int(cur.lastrowid))  # type: ignore[return-value]

    def delete_glossary(self, glossary_id: int) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM ctx_glossary WHERE id = ?", (glossary_id,))
            self._conn.commit()
            return cur.rowcount > 0

    def find_glossary_by_term(self, project_id: Optional[int], biz_term: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            if project_id is None:
                row = self._conn.execute(
                    "SELECT * FROM ctx_glossary WHERE project_id IS NULL AND biz_term = ?",
                    (biz_term,),
                ).fetchone()
            else:
                row = self._conn.execute(
                    "SELECT * FROM ctx_glossary WHERE project_id = ? AND biz_term = ?",
                    (int(project_id), biz_term),
                ).fetchone()
        return self._map_glossary(row) if row else None

    def export_glossary_text(self, project_id: Any = UNSET) -> str:
        entries = self.list_glossary(project_id)
        items = [
            {
                "bizTerm": e["bizTerm"],
                "aliases": e["aliases"],
                "definition": e["definition"],
                "codeMapping": e["codeMapping"],
                "boundaryNotes": e["boundaryNotes"],
            }
            for e in entries
        ]
        return json.dumps(items, ensure_ascii=False, indent=2)

    def import_glossary_text(self, payload_text: str, project_id: Optional[int] = None) -> Tuple[int, int]:
        raw = (payload_text or "").strip()
        if not raw:
            raise ValueError("导入内容为空，请粘贴词典 JSON")
        try:
            parsed_json = json.loads(raw)
        except ValueError:
            raise ValueError("导入内容不是合法的 JSON")
        candidate = parsed_json
        if isinstance(parsed_json, dict) and "entries" in parsed_json:
            candidate = parsed_json["entries"]
        try:
            items = parse_glossary_import(candidate)
        except SchemaError as exc:
            raise ValueError(f"词典 JSON 校验失败：{exc}")
        imported = 0
        skipped = 0
        for item in items:
            term = item["bizTerm"].strip()
            if self.find_glossary_by_term(project_id, term) is not None:
                skipped += 1
                continue
            self.upsert_glossary(
                {
                    "projectId": project_id,
                    "bizTerm": term,
                    "aliases": item["aliases"],
                    "definition": item["definition"],
                    "codeMapping": item["codeMapping"],
                    "boundaryNotes": item["boundaryNotes"],
                }
            )
            imported += 1
        return imported, skipped

    # ------------------------------------------------------------------
    # 业务规范单
    # ------------------------------------------------------------------
    @staticmethod
    def _map_spec(row: sqlite3.Row) -> Dict[str, Any]:
        answers = _parse_json(row["clarify_answers_json"], {})
        if not isinstance(answers, dict):
            answers = {}
        delta_raw = _parse_json(row["delta_spec_json"], {})
        try:
            delta_spec = parse_delta_spec(delta_raw if isinstance(delta_raw, dict) else {})
        except SchemaError:
            delta_spec = empty_delta_spec()
        return {
            "id": row["id"],
            "specNo": row["spec_no"],
            "projectId": row["project_id"],
            "title": row["title"],
            "scenario": row["scenario"],
            "rawInput": row["raw_input"],
            "matchedGlossary": _parse_json(row["matched_glossary_json"], []),
            "clarifyQuestions": _parse_json(row["clarify_questions_json"], []),
            "clarifyAnswers": answers.get("answers") or {},
            "customNotes": answers.get("customNotes") or {},
            "bizChecklistMd": row["biz_checklist_md"],
            "deltaSpec": delta_spec,
            "bizPromptMd": row["biz_prompt_md"],
            "devPromptMd": row["dev_prompt_md"],
            "status": row["status"],
            "createdAt": row["created_at"],
            "updatedAt": row["updated_at"],
        }

    def create_spec(self, data: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            cur = self._conn.execute(
                """INSERT INTO ctx_biz_spec
                    (spec_no, project_id, title, scenario, raw_input, matched_glossary_json,
                     clarify_questions_json, status)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    data["specNo"],
                    data.get("projectId"),
                    data["title"],
                    data["scenario"],
                    data["rawInput"],
                    json.dumps(data.get("matchedGlossary") or [], ensure_ascii=False),
                    json.dumps(data.get("clarifyQuestions") or [], ensure_ascii=False),
                    data.get("status") or "draft",
                ),
            )
            self._conn.commit()
            return self.get_spec(int(cur.lastrowid))  # type: ignore[return-value]

    def get_spec(self, spec_id: int) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute("SELECT * FROM ctx_biz_spec WHERE id = ?", (spec_id,)).fetchone()
        return self._map_spec(row) if row else None

    def get_spec_by_no(self, spec_no: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM ctx_biz_spec WHERE spec_no = ?", (spec_no,)
            ).fetchone()
        return self._map_spec(row) if row else None

    def list_spec_summaries(self) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """SELECT id, spec_no, title, scenario, status, project_id, updated_at
                   FROM ctx_biz_spec ORDER BY updated_at DESC, id DESC"""
            ).fetchall()
        return [
            {
                "id": r["id"],
                "specNo": r["spec_no"],
                "title": r["title"],
                "scenario": r["scenario"],
                "status": r["status"],
                "projectId": r["project_id"],
                "updatedAt": r["updated_at"],
            }
            for r in rows
        ]

    def update_spec(self, spec_id: int, patch: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            row = self._conn.execute("SELECT * FROM ctx_biz_spec WHERE id = ?", (spec_id,)).fetchone()
            if not row:
                raise ValueError("业务规范单不存在")
            current = self._map_spec(row)

            def pick(key: str, current_key: Optional[str] = None) -> Any:
                ck = current_key or key
                if key in patch and patch[key] is not None:
                    return patch[key]
                return current[ck]

            project_id = patch["projectId"] if "projectId" in patch else current["projectId"]
            clarify_answers = patch.get("clarifyAnswers")
            if clarify_answers is None:
                clarify_answers = {
                    "answers": current["clarifyAnswers"],
                    "customNotes": current["customNotes"],
                }
            delta_spec = pick("deltaSpec")
            self._conn.execute(
                """UPDATE ctx_biz_spec SET
                    spec_no = ?, project_id = ?, title = ?, matched_glossary_json = ?,
                    clarify_questions_json = ?, clarify_answers_json = ?, biz_checklist_md = ?,
                    delta_spec_json = ?, biz_prompt_md = ?, dev_prompt_md = ?, status = ?,
                    updated_at = datetime('now', 'localtime')
                   WHERE id = ?""",
                (
                    pick("specNo"),
                    project_id,
                    pick("title"),
                    json.dumps(pick("matchedGlossary"), ensure_ascii=False),
                    json.dumps(pick("clarifyQuestions"), ensure_ascii=False),
                    json.dumps(clarify_answers, ensure_ascii=False),
                    pick("bizChecklistMd"),
                    json.dumps(delta_spec, ensure_ascii=False),
                    pick("bizPromptMd"),
                    pick("devPromptMd"),
                    pick("status"),
                    spec_id,
                ),
            )
            self._conn.commit()
            return self.get_spec(spec_id)  # type: ignore[return-value]

    def delete_spec(self, spec_id: int) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM ctx_biz_spec WHERE id = ?", (spec_id,))
            self._conn.commit()
            return cur.rowcount > 0

    def next_spec_no(self, date: Optional[datetime] = None) -> str:
        date = date or datetime.now()
        prefix = f"REQ-{date.year:04d}{date.month:02d}{date.day:02d}-"
        with self._lock:
            rows = self._conn.execute(
                "SELECT spec_no FROM ctx_biz_spec WHERE spec_no LIKE ?", (f"{prefix}%",)
            ).fetchall()
            max_n = 0
            for r in rows:
                tail = r["spec_no"][len(prefix):]
                m = re.match(r"\d+", tail)
                if m:
                    n = int(m.group())
                    if n > max_n:
                        max_n = n
            candidate = f"{prefix}{max_n + 1:03d}"
            while self._conn.execute(
                "SELECT 1 FROM ctx_biz_spec WHERE spec_no = ?", (candidate,)
            ).fetchone():
                max_n += 1
                candidate = f"{prefix}{max_n + 1:03d}"
            return candidate

    def ensure_unique_spec_no(self, desired: str) -> str:
        with self._lock:
            if not self._conn.execute(
                "SELECT 1 FROM ctx_biz_spec WHERE spec_no = ?", (desired,)
            ).fetchone():
                return desired
            n = 2
            while self._conn.execute(
                "SELECT 1 FROM ctx_biz_spec WHERE spec_no = ?", (f"{desired}-IMP{n}",)
            ).fetchone():
                n += 1
            return f"{desired}-IMP{n}"

    # ------------------------------------------------------------------
    # 规则体检记录
    # ------------------------------------------------------------------
    def insert_audit(
        self, project_id: int, score: int, root_line_count: int, issues: List[Dict[str, Any]]
    ) -> int:
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO ctx_audit_log (project_id, score, root_line_count, issues_json) VALUES (?, ?, ?, ?)",
                (int(project_id), int(score), int(root_line_count), json.dumps(issues, ensure_ascii=False)),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def get_latest_audit(self, project_id: int) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM ctx_audit_log WHERE project_id = ? ORDER BY id DESC LIMIT 1",
                (project_id,),
            ).fetchone()
        if not row:
            return None
        issues = _parse_json(row["issues_json"], [])
        return {
            "id": row["id"],
            "projectId": row["project_id"],
            "score": row["score"],
            "rootLineCount": row["root_line_count"],
            "issues": issues if isinstance(issues, list) else [],
            "createdAt": row["created_at"],
        }

    # ------------------------------------------------------------------
    # 系统设置
    # ------------------------------------------------------------------
    def _raw_settings(self) -> Dict[str, Any]:
        with self._lock:
            rows = self._conn.execute("SELECT key, value_json FROM ctx_settings").fetchall()
        result: Dict[str, Any] = {}
        for row in rows:
            try:
                result[row["key"]] = json.loads(row["value_json"])
            except ValueError:
                continue
        return result

    def _set_setting_row(self, key: str, value: Any) -> None:
        with self._lock:
            self._conn.execute(
                """INSERT INTO ctx_settings (key, value_json, updated_at)
                   VALUES (?, ?, datetime('now', 'localtime'))
                   ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json,
                     updated_at = excluded.updated_at""",
                (key, json.dumps(value, ensure_ascii=False)),
            )
            self._conn.commit()

    def get_settings(self) -> Dict[str, Any]:
        raw = self._raw_settings()
        llm = raw.get("llm") if isinstance(raw.get("llm"), dict) else {}
        mcp = raw.get("mcp") if isinstance(raw.get("mcp"), dict) else {}
        shortcut = raw.get("shortcut") if isinstance(raw.get("shortcut"), dict) else {}
        ui = raw.get("ui") if isinstance(raw.get("ui"), dict) else {}

        def default(key: str) -> Dict[str, Any]:
            return dict(DEFAULT_SETTINGS[key])  # type: ignore[arg-type]

        d_llm = default("llm")
        d_mcp = default("mcp")
        d_shortcut = default("shortcut")
        d_ui = default("ui")

        try:
            port = int(mcp.get("port") or 0)
        except (TypeError, ValueError):
            port = 0
        profiles = llm.get("profiles")
        if not isinstance(profiles, list):
            profiles = d_llm["profiles"]
        # AI API Key 统一从公共配置读取
        api_key = str(self.shared_config.section("ai").get("api_key") or "")
        profiles = [
            {**profile, "apiKey": api_key} if isinstance(profile, dict) else profile
            for profile in profiles
        ]
        result_ui: Dict[str, Any] = {
            "theme": "dark" if ui.get("theme") == "dark" else "light",
            "mode": "dev" if ui.get("mode") == "dev" else "biz",
        }
        if ui.get("currentProjectId") is not None:
            result_ui["currentProjectId"] = ui.get("currentProjectId")
        return {
            "llm": {
                "profiles": profiles,
                "fastProfileId": llm.get("fastProfileId") or d_llm["fastProfileId"],
                "strongProfileId": llm.get("strongProfileId") or d_llm["strongProfileId"],
            },
            "mcp": {"port": port if port > 0 else DEFAULT_MCP_PORT},
            "shortcut": {
                "enabled": bool(shortcut.get("enabled", d_shortcut["enabled"])),
                "accelerator": shortcut.get("accelerator") or d_shortcut["accelerator"],
            },
            "ui": result_ui,
        }

    @staticmethod
    def _strip_profile_keys(profiles: Any) -> Any:
        if not isinstance(profiles, list):
            return profiles
        return [
            {**profile, "apiKey": ""} if isinstance(profile, dict) else profile
            for profile in profiles
        ]

    def save_settings(self, patch: Dict[str, Any]) -> Dict[str, Any]:
        current = self.get_settings()
        patch = dict(patch)
        llm_patch = patch.get("llm")
        if isinstance(llm_patch, dict) and isinstance(llm_patch.get("profiles"), list):
            profiles = llm_patch["profiles"]
            current_llm = current.get("llm") or {}
            active_id = (
                llm_patch.get("fastProfileId")
                or llm_patch.get("strongProfileId")
                or current_llm.get("fastProfileId")
                or current_llm.get("strongProfileId")
            )
            picked = next(
                (p for p in profiles if isinstance(p, dict) and p.get("id") == active_id),
                None,
            )
            if picked is None:
                picked = next(
                    (p for p in profiles if isinstance(p, dict) and str(p.get("apiKey") or "").strip()),
                    None,
                )
            if picked is None:
                picked = next((p for p in profiles if isinstance(p, dict)), None)
            api_key = str((picked or {}).get("apiKey") or "").strip()
            self.shared_config.section("ai")["api_key"] = api_key
            try:
                self.shared_config.save()
            except OSError:
                pass
            llm_patch = dict(llm_patch)
            llm_patch["profiles"] = self._strip_profile_keys(profiles)
            patch["llm"] = llm_patch
        for section in ("llm", "mcp", "shortcut", "ui"):
            if isinstance(patch.get(section), dict):
                merged = dict(current.get(section) or {})
                merged.update(patch[section])
                if section == "llm":
                    merged["profiles"] = self._strip_profile_keys(merged.get("profiles"))
                self._set_setting_row(section, merged)
        return self.get_settings()

    def resolve_profile(self, role: str) -> Dict[str, Any]:
        settings = self.get_settings()
        llm = settings["llm"]
        profile_id = llm["fastProfileId"] if role == "fast" else llm["strongProfileId"]
        profiles = llm["profiles"]
        profile = next((p for p in profiles if isinstance(p, dict) and p.get("id") == profile_id), None)
        if profile is None:
            profile = profiles[0] if profiles else None
        if not profile:
            raise ValueError("尚未配置模型：请先到「设置」页添加 OpenAI 兼容模型配置")
        if not (profile.get("baseUrl") or "").strip() or not (profile.get("modelName") or "").strip():
            name = profile.get("name") or profile.get("id") or ""
            raise ValueError(f"模型配置「{name}」缺少 baseUrl 或模型名称，请到「设置」页补全")
        return profile
