"""统一 JSON 配置读写（默认存放于 ~/.niuma_workbench）。"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any, Dict, Iterable, Optional

from niuma.paths import app_data_dir


class JsonConfig:
    """带默认值合并与原子写入的 JSON 配置。"""

    def __init__(
        self,
        name: str,
        defaults: Optional[Dict[str, Any]] = None,
        base_dir: Optional[Path] = None,
    ) -> None:
        self.path = (base_dir or app_data_dir()) / name
        self._defaults: Dict[str, Any] = dict(defaults or {})
        self.data: Dict[str, Any] = self._load()

    def _load(self) -> Dict[str, Any]:
        data = dict(self._defaults)
        if not self.path.exists():
            return data
        try:
            loaded = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return data
        if isinstance(loaded, dict):
            data.update(loaded)
        return data

    def get(self, key: str, default: Any = None) -> Any:
        return self.data.get(key, default)

    def set(self, key: str, value: Any) -> None:
        self.data[key] = value

    def update(self, values: Dict[str, Any]) -> None:
        self.data.update(values)

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            dir=str(self.path.parent), prefix=self.path.name, suffix=".tmp"
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(self.data, f, ensure_ascii=False, indent=2)
            os.replace(tmp_name, self.path)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise

    def import_from(self, candidates: Iterable[Path]) -> bool:
        """从旧版 JSON 配置导入缺失项；成功导入返回 True。"""
        for candidate in candidates:
            try:
                if not candidate.exists():
                    continue
                loaded = json.loads(candidate.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(loaded, dict):
                continue
            for key, value in loaded.items():
                self._defaults.setdefault(key, value)
                self.data.setdefault(key, value)
            return True
        return False
