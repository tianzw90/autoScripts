"""合同模块配置：新配置、旧版配置/流水号导入与默认数据。"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from niuma.paths import app_data_dir, config_dir


DEFAULT_SETTINGS: Dict[str, Any] = {
    "mode": "合同(contract)",
    "net": "两个都发",
    "push_type": "新增(add)",
    "contract_id": "",
    "base_url": "",
    "public_key": "",
    "private_key": "",
    "timeout": "10",
    "auto_name": True,
    "auto_code": True,
}


def _default_config_path() -> Path:
    return (
        Path(__file__).resolve().parent
        / "resources"
        / "default_config.json"
    )


def load_default_config() -> Dict[str, Any]:
    try:
        data = json.loads(_default_config_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    settings = dict(DEFAULT_SETTINGS)
    settings.update(data.get("settings") or {})
    data["settings"] = settings
    return data


class ContractConfigStore:
    """~/.niuma_workbench/config/contract.json 与流水状态文件。"""

    def __init__(
        self,
        base_dir: Optional[Path] = None,
        legacy_locations: Optional[List[Path]] = None,
    ) -> None:
        base = base_dir or config_dir()
        self.path = base / "contract.json"
        self.state_path = (base_dir or app_data_dir()) / "contract_state.json"
        self._legacy_locations_override = legacy_locations

    # ---------------- 读取 ----------------
    def load_startup(self) -> Tuple[Dict[str, Any], Optional[Path], str]:
        """返回 (配置, 来源路径, 来源类型 new/legacy/default)。"""
        if self.path.exists():
            data = self._read(self.path)
            if data is not None:
                return data, self.path, "new"
        legacy = self.find_legacy_config()
        if legacy is not None:
            data = self._read(legacy)
            if data is not None:
                return data, legacy, "legacy"
        return load_default_config(), None, "default"

    def load_file(self, path: Path) -> Optional[Dict[str, Any]]:
        return self._read(Path(path))

    @staticmethod
    def _read(path: Path) -> Optional[Dict[str, Any]]:
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict):
            return None
        settings = dict(DEFAULT_SETTINGS)
        settings.update(data.get("settings") or {})
        data["settings"] = settings
        return data

    # ---------------- 保存 ----------------
    def save(self, data: Dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            dir=str(self.path.parent), prefix=self.path.name, suffix=".tmp"
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(data, handle, ensure_ascii=False, indent=2)
            os.replace(tmp_name, self.path)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise

    # ---------------- 旧版探测 ----------------
    def legacy_locations(self) -> List[Path]:
        if self._legacy_locations_override is not None:
            return list(self._legacy_locations_override)
        locations: List[Path] = []
        local_appdata = os.environ.get("LOCALAPPDATA")
        if local_appdata:
            locations.append(Path(local_appdata) / "Programs" / "合同下发客户端")
        if getattr(sys, "frozen", False):
            locations.append(Path(sys.executable).resolve().parent)
        locations.append(
            Path(r"D:\WorkProject\GitHub\autoScripts") / "contract_dispatch"
        )
        try:
            workspace = Path(__file__).resolve().parents[4]
            locations.append(workspace / "contract_dispatch")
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

    def find_legacy_config(self) -> Optional[Path]:
        for location in self.legacy_locations():
            candidate = location / "contract_client_config.json"
            if candidate.exists() and self._read(candidate) is not None:
                return candidate
        return None

    def find_legacy_state(self) -> Optional[Path]:
        for location in self.legacy_locations():
            candidate = location / "contract_client_state.json"
            if candidate.exists():
                return candidate
        return None

    def ensure_state_import(self) -> None:
        """新流水状态不存在时从旧目录复制一次。"""
        if self.state_path.exists():
            return
        legacy = self.find_legacy_state()
        if legacy is None:
            return
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(legacy, self.state_path)
        except OSError:
            pass
