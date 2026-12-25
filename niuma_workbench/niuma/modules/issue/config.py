"""Issue 模块配置：默认值、读写与旧版 client_config/config 迁移。"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional

from niuma.paths import config_dir
from niuma.services.shared_config import SharedConfigStore, get_shared_config


DEFAULTS: Dict[str, str] = {
    "gitlab_url": "",
    "token": "",
    "project": "",
}

# 本模块字段 → 公共配置 gitlab 字段
SHARED_GITLAB_KEYS = {
    "gitlab_url": "url",
    "token": "token",
    "project": "project",
}


def _read_legacy(path: Path) -> Optional[Dict[str, str]]:
    """读取旧配置并归一化为 GUI 三键；非法文件返回 None。"""
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None

    project = str(raw.get("project") or "")
    if not project:
        projects = raw.get("projects") or []
        if projects:
            first = projects[0]
            if isinstance(first, dict):
                project = str(first.get("project") or "")
            else:
                project = str(first)
    return {
        "gitlab_url": str(raw.get("gitlab_url") or ""),
        "token": str(raw.get("token") or ""),
        "project": project,
    }


class IssueConfigStore:
    """~/.niuma_workbench/config/issue_tracker.json 的读写与旧配置导入。

    GitLab 连接信息统一读写公共配置 ``shared_config.json``。
    """

    def __init__(
        self,
        base_dir: Optional[Path] = None,
        shared_store: Optional[SharedConfigStore] = None,
    ) -> None:
        self.path = (base_dir or config_dir()) / "issue_tracker.json"
        if shared_store is not None:
            self.shared = shared_store
        elif base_dir is not None:
            self.shared = SharedConfigStore(base_dir=Path(base_dir))
        else:
            self.shared = get_shared_config()
        self.data: Dict[str, str] = self._load(self.path)
        self._apply_shared_overlay()

    def _apply_shared_overlay(self) -> None:
        gitlab = self.shared.section("gitlab")
        for data_key, shared_key in SHARED_GITLAB_KEYS.items():
            value = gitlab.get(shared_key)
            if value is not None:
                self.data[data_key] = str(value)

    def reload_shared(self) -> None:
        self.shared.reload()
        self._apply_shared_overlay()

    @staticmethod
    def _load(path: Path) -> Dict[str, str]:
        merged = dict(DEFAULTS)
        if not path.exists():
            return merged
        try:
            loaded = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            return merged
        if isinstance(loaded, dict):
            for key in DEFAULTS:
                merged[key] = str(loaded.get(key) or "")
        return merged

    def exists(self) -> bool:
        if self.path.exists():
            return True
        gitlab = self.shared.section("gitlab")
        return any(str(gitlab.get(key) or "").strip() for key in SHARED_GITLAB_KEYS.values())

    def save(self) -> None:
        gitlab = self.shared.section("gitlab")
        for data_key, shared_key in SHARED_GITLAB_KEYS.items():
            gitlab[shared_key] = self.data.get(data_key, "")
        self.shared.save()

    @staticmethod
    def legacy_locations() -> List[Path]:
        locations: List[Path] = []
        local_appdata = os.environ.get("LOCALAPPDATA")
        if local_appdata:
            locations.append(
                Path(local_appdata) / "Programs" / "版本Issue汇总客户端"
            )
        locations.append(
            Path(r"D:\WorkProject\GitHub\autoScripts")
            / "git_release_issue_tracker"
        )
        if getattr(sys, "frozen", False):
            locations.append(Path(sys.executable).resolve().parent)
        try:
            workspace = Path(__file__).resolve().parents[4]
            locations.append(workspace / "git_release_issue_tracker")
        except IndexError:
            pass

        unique: List[Path] = []
        seen = set()
        for location in locations:
            key = str(location)
            if key not in seen:
                seen.add(key)
                unique.append(location)
        return unique

    def find_legacy(self) -> Optional[Path]:
        if self.exists():
            return None
        for location in self.legacy_locations():
            for name in ("client_config.json", "config.json"):
                candidate = location / name
                if not candidate.exists():
                    continue
                if _read_legacy(candidate) is not None:
                    return candidate
        return None

    def import_legacy(self, path: Path) -> bool:
        loaded = _read_legacy(path)
        if loaded is None:
            return False
        self.data.update(loaded)
        return True
