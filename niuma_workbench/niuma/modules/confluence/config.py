"""Confluence 模块配置：默认值、读写与旧版 config.json 迁移。"""

from __future__ import annotations

import copy
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional

from niuma.modules.confluence.services.release_template import (
    DEFAULT_PAGE_TEMPLATE,
    DEFAULT_TEMPLATE_NAME,
    SQL_FLOW_DEFAULT_BRANCH,
    upgrade_legacy_default_template,
)
from niuma.paths import config_dir
from niuma.services.shared_config import SharedConfigStore, get_shared_config


DEFAULT_TITLE_TEMPLATE = "版本发布 - {version}"

# 连接信息统一存到公共配置，不再写死在 confluence.json 里。
SHARED_CONFLUENCE_KEYS = {
    "confluence_url": "url",
    "auth_type": "auth_type",
    "email": "email",
    "username": "username",
    "password": "password",
    "token": "token",
    "verify_ssl": "verify_ssl",
    "timeout": "timeout",
}
SHARED_GITLAB_KEYS = {
    "gitlab_url": "url",
    "gitlab_token": "token",
    "gitlab_project": "project",
    "gitlab_verify_ssl": "verify_ssl",
    "gitlab_timeout": "timeout",
}

DEFAULTS: Dict[str, Any] = {
    "confluence_url": "",
    "auth_type": "pat",
    "email": "",
    "username": "",
    "password": "",
    "token": "",
    "space_key": "",
    "parent_page_id": "",
    "page_title_template": DEFAULT_TITLE_TEMPLATE,
    "page_templates": {
        DEFAULT_TEMPLATE_NAME: DEFAULT_PAGE_TEMPLATE,
    },
    "selected_template": DEFAULT_TEMPLATE_NAME,
    "sql_flow_branch": SQL_FLOW_DEFAULT_BRANCH,
    "verify_ssl": True,
    "timeout": 30,
    "gitlab_url": "",
    "gitlab_token": "",
    "gitlab_project": "",
    "gitlab_milestone_state": "all",
    "gitlab_verify_ssl": True,
    "gitlab_timeout": 30,
}


class ConfluenceConfigStore:
    """~/.niuma_workbench/config/confluence.json 的读写与旧配置导入。

    连接信息（知识库 / GitLab 的地址、Token 等）统一读写公共配置
    ``shared_config.json``，本文件只保留模板、空间目录等模块自身设置。
    """

    def __init__(
        self,
        base_dir: Optional[Path] = None,
        shared_store: Optional[SharedConfigStore] = None,
    ) -> None:
        self.path = (base_dir or config_dir()) / "confluence.json"
        if shared_store is not None:
            self.shared = shared_store
        elif base_dir is not None:
            self.shared = SharedConfigStore(base_dir=Path(base_dir))
        else:
            self.shared = get_shared_config()
        self.data: Dict[str, Any] = self._load(self.path)
        self._apply_shared_overlay()

    def _apply_shared_overlay(self) -> None:
        confluence = self.shared.section("confluence")
        for data_key, shared_key in SHARED_CONFLUENCE_KEYS.items():
            self.data[data_key] = confluence.get(
                shared_key, self.data.get(data_key)
            )
        gitlab = self.shared.section("gitlab")
        for data_key, shared_key in SHARED_GITLAB_KEYS.items():
            self.data[data_key] = gitlab.get(shared_key, self.data.get(data_key))

    def _sync_connection_to_shared(self) -> None:
        confluence = self.shared.section("confluence")
        for data_key, shared_key in SHARED_CONFLUENCE_KEYS.items():
            if data_key in self.data:
                confluence[shared_key] = self.data[data_key]
        gitlab = self.shared.section("gitlab")
        for data_key, shared_key in SHARED_GITLAB_KEYS.items():
            if data_key in self.data:
                gitlab[shared_key] = self.data[data_key]

    def reload_shared(self) -> None:
        """重新读取公共配置并刷新连接字段（不改动模板等模块设置）。"""
        self.shared.reload()
        self._apply_shared_overlay()

    @staticmethod
    def _load(path: Path) -> Dict[str, Any]:
        merged: Dict[str, Any] = copy.deepcopy(DEFAULTS)
        if not path.exists():
            return merged
        try:
            loaded = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            return merged
        if isinstance(loaded, dict):
            merged.update(loaded)
        templates = merged.get("page_templates")
        if isinstance(templates, dict) and DEFAULT_TEMPLATE_NAME in templates:
            upgraded = dict(templates)
            content = upgraded.get(DEFAULT_TEMPLATE_NAME)
            if isinstance(content, str):
                upgraded[DEFAULT_TEMPLATE_NAME] = upgrade_legacy_default_template(
                    content
                )
            merged["page_templates"] = upgraded
        return merged

    def exists(self) -> bool:
        if self.path.exists():
            return True
        confluence = self.shared.section("confluence")
        return bool(
            str(confluence.get("url") or "").strip()
            or str(confluence.get("token") or "").strip()
        )

    def save(self) -> None:
        # 连接信息写入公共配置，confluence.json 只保留模块自身设置
        self._sync_connection_to_shared()
        self.shared.save()
        payload = {
            key: value
            for key, value in self.data.items()
            if key not in SHARED_CONFLUENCE_KEYS
            and key not in SHARED_GITLAB_KEYS
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            dir=str(self.path.parent), prefix=self.path.name, suffix=".tmp"
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=2)
            os.replace(tmp_name, self.path)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise

    @staticmethod
    def legacy_candidates() -> List[Path]:
        candidates: List[Path] = []
        local_appdata = os.environ.get("LOCALAPPDATA")
        if local_appdata:
            candidates.append(
                Path(local_appdata)
                / "Programs"
                / "Confluence发布客户端"
                / "config.json"
            )
        if getattr(sys, "frozen", False):
            candidates.append(Path(sys.executable).resolve().parent / "config.json")
        # 本机开发/项目目录安装的旧客户端
        candidates.append(
            Path(r"D:\WorkProject\GitHub\autoScripts")
            / "confluence_publisher"
            / "config.json"
        )
        try:
            workspace = Path(__file__).resolve().parents[4]
            candidates.append(workspace / "confluence_publisher" / "config.json")
        except IndexError:
            pass
        unique: List[Path] = []
        seen = set()
        for candidate in candidates:
            key = str(candidate)
            if key not in seen:
                seen.add(key)
                unique.append(candidate)
        return unique

    def find_legacy(self) -> Optional[Path]:
        if self.exists():
            return None
        for candidate in self.legacy_candidates():
            if candidate.exists():
                return candidate
        return None

    def import_legacy(self, path: Path) -> None:
        """旧配置的值覆盖默认值，但保留新配置中的未知键。"""
        loaded = self._load(path)
        self.data.update(loaded)
