"""公共配置：统一管理知识库（Confluence）、GitLab 与 AI API Key。

各模块（知识库发布、版本 Issue 汇总、提示词工坊等）需要这些连接信息时
统一从本配置读取，配置文件位于 ``~/.niuma_workbench/config/shared_config.json``。
首次加载且文件不存在时，会自动从旧模块配置（confluence.json、
issue_tracker.json、forge.db）迁移已有值。
"""

from __future__ import annotations

import copy
import json
import os
import sqlite3
import tempfile
from pathlib import Path
from typing import Any, Dict, Optional

from niuma.paths import app_data_dir, config_dir

DEFAULTS: Dict[str, Dict[str, Any]] = {
    "confluence": {
        "url": "",
        "auth_type": "pat",
        "email": "",
        "username": "",
        "password": "",
        "token": "",
        "verify_ssl": True,
        "timeout": 30,
    },
    "gitlab": {
        "url": "",
        "token": "",
        "project": "",
        "verify_ssl": True,
        "timeout": 30,
    },
    "ai": {
        "api_key": "",
    },
}

# 旧 confluence.json 字段 → 公共配置字段
_CONFLUENCE_LEGACY = {
    "url": "confluence_url",
    "auth_type": "auth_type",
    "email": "email",
    "username": "username",
    "password": "password",
    "token": "token",
    "verify_ssl": "verify_ssl",
    "timeout": "timeout",
}
_CONFLUENCE_GITLAB_LEGACY = {
    "url": "gitlab_url",
    "token": "gitlab_token",
    "project": "gitlab_project",
    "verify_ssl": "gitlab_verify_ssl",
    "timeout": "gitlab_timeout",
}
_ISSUE_GITLAB_LEGACY = {
    "url": "gitlab_url",
    "token": "token",
    "project": "project",
}


def _read_json_object(path: Path) -> Optional[Dict[str, Any]]:
    try:
        loaded = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    return loaded if isinstance(loaded, dict) else None


def _non_empty(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    return True


def pick_forge_profile(llm: Any) -> Dict[str, Any]:
    """从旧 forge.db 的 llm 设置中挑选当前使用的模型配置。"""
    if not isinstance(llm, dict):
        return {}
    profiles = [p for p in (llm.get("profiles") or []) if isinstance(p, dict)]
    if not profiles:
        return {}
    for role_key in ("fastProfileId", "strongProfileId"):
        role_id = llm.get(role_key)
        for profile in profiles:
            if role_id and profile.get("id") == role_id:
                return profile
    return profiles[0]


def _read_forge_api_key(db_path: Path) -> str:
    if not db_path.exists():
        return ""
    conn = None
    try:
        conn = sqlite3.connect(str(db_path))
        row = conn.execute(
            "SELECT value_json FROM ctx_settings WHERE key = 'llm'"
        ).fetchone()
    except sqlite3.Error:
        return ""
    finally:
        if conn is not None:
            try:
                conn.close()
            except sqlite3.Error:
                pass
    if not row:
        return ""
    try:
        llm = json.loads(row[0])
    except (TypeError, ValueError):
        return ""
    profile = pick_forge_profile(llm)
    return str(profile.get("apiKey") or "").strip()


class SharedConfigStore:
    """``~/.niuma_workbench/config/shared_config.json`` 的读写与旧配置迁移。"""

    def __init__(self, base_dir: Optional[Path] = None) -> None:
        self._using_default_dir = base_dir is None
        self.base_dir = Path(base_dir) if base_dir is not None else config_dir()
        self.path = self.base_dir / "shared_config.json"
        self.data: Dict[str, Dict[str, Any]] = self._load()
        if not self.path.exists() and self._migrate_legacy():
            try:
                self.save()
            except OSError:
                pass

    # ---------------- 读取 / 写入 ----------------
    @staticmethod
    def _merge(loaded: Optional[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
        data = copy.deepcopy(DEFAULTS)
        if not isinstance(loaded, dict):
            return data
        for section, defaults in DEFAULTS.items():
            raw = loaded.get(section)
            if isinstance(raw, dict):
                merged = copy.deepcopy(defaults)
                merged.update(raw)
                data[section] = merged
        return data

    def _load(self) -> Dict[str, Dict[str, Any]]:
        if not self.path.exists():
            return copy.deepcopy(DEFAULTS)
        return self._merge(_read_json_object(self.path))

    def reload(self) -> None:
        """从磁盘重新加载（文件不存在或损坏时保持当前内存值）。"""
        if not self.path.exists():
            return
        loaded = _read_json_object(self.path)
        if loaded is None:
            return
        self.data = self._merge(loaded)

    def exists(self) -> bool:
        return self.path.exists()

    def section(self, name: str) -> Dict[str, Any]:
        return self.data.setdefault(name, copy.deepcopy(DEFAULTS.get(name, {})))

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            dir=str(self.path.parent), prefix=self.path.name, suffix=".tmp"
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(self.data, handle, ensure_ascii=False, indent=2)
            os.replace(tmp_name, self.path)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise

    # ---------------- 旧配置迁移 ----------------
    def _migrate_legacy(self) -> bool:
        changed = False
        confluence_path = self.base_dir / "confluence.json"
        issue_path = self.base_dir / "issue_tracker.json"
        conf = _read_json_object(confluence_path) or {}
        issue = _read_json_object(issue_path) or {}

        confluence_section = self.data["confluence"]
        for key, legacy_key in _CONFLUENCE_LEGACY.items():
            value = conf.get(legacy_key)
            if _non_empty(value):
                confluence_section[key] = value
                changed = True

        # GitLab 信息可能同时存在于两份旧配置里，以更新时间较新的为准，缺的互补
        sources = []
        for path, raw, mapping in (
            (confluence_path, conf, _CONFLUENCE_GITLAB_LEGACY),
            (issue_path, issue, _ISSUE_GITLAB_LEGACY),
        ):
            if raw:
                try:
                    mtime = path.stat().st_mtime
                except OSError:
                    mtime = 0.0
                sources.append((mtime, raw, mapping))
        sources.sort(key=lambda item: item[0], reverse=True)
        gitlab_section = self.data["gitlab"]
        filled: set = set()
        for _mtime, raw, mapping in sources:
            for key, legacy_key in mapping.items():
                value = raw.get(legacy_key)
                if key not in filled and _non_empty(value):
                    gitlab_section[key] = value
                    filled.add(key)
                    changed = True

        if self._using_default_dir:
            api_key = _read_forge_api_key(app_data_dir() / "forge" / "forge.db")
            if api_key:
                self.data["ai"]["api_key"] = api_key
                changed = True
        return changed


_default_store: Optional[SharedConfigStore] = None


def get_shared_config() -> SharedConfigStore:
    """进程内共享的公共配置单例，各模块编辑后可立即互相看到。"""
    global _default_store
    if _default_store is None:
        _default_store = SharedConfigStore()
    return _default_store
