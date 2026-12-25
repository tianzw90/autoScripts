"""统一的数据目录与日志目录。"""

from __future__ import annotations

import sys
from pathlib import Path

APP_DIR_NAME = ".niuma_workbench"


def resource_path(*parts: str) -> Path:
    """定位源码/打包后的资源文件。"""
    if getattr(sys, "frozen", False):
        base = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    else:
        base = Path(__file__).resolve().parents[1]
    return base.joinpath(*parts)


def app_icon_path() -> Path:
    return resource_path("niuma", "ui", "assets", "app.ico")


def app_data_dir() -> Path:
    path = Path.home() / APP_DIR_NAME
    path.mkdir(parents=True, exist_ok=True)
    return path


def logs_dir() -> Path:
    path = app_data_dir() / "logs"
    path.mkdir(parents=True, exist_ok=True)
    return path


def config_dir() -> Path:
    path = app_data_dir() / "config"
    path.mkdir(parents=True, exist_ok=True)
    return path


def ensure_app_dirs() -> None:
    app_data_dir()
    logs_dir()
    config_dir()
