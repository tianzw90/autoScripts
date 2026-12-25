"""数据库备份与跨库对比模块：复用原 db 工具的三页签界面。"""

from __future__ import annotations

from typing import Callable

from PySide6.QtWidgets import QTabWidget, QVBoxLayout, QWidget

from niuma.modules.dbdiff.config.local_store import LocalStore
from niuma.modules.dbdiff.ui.tab_datasource import DataSourceTab
from niuma.modules.dbdiff.ui.tab_direct_compare import DirectCompareTab
from niuma.modules.dbdiff.ui.tab_version_backup import VersionBackupTab


class DbDiffModule(QWidget):
    """数据库引擎：数据源管理 / 版本备份 / 跨库对比。"""

    def __init__(
        self,
        log_fn: Callable[[str, str], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.store = LocalStore()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.tabs = QTabWidget()
        self.tab_ds = DataSourceTab(self.store, log_fn)
        self.tab_bak = VersionBackupTab(self.store, log_fn)
        self.tab_cmp = DirectCompareTab(self.store, log_fn)

        self.tab_ds.datasources_changed.connect(self.tab_bak.refresh_datasources)
        self.tab_ds.datasources_changed.connect(self.tab_cmp.refresh_datasources)
        self.tab_bak.datasources_changed.connect(self.tab_ds.reload_list)
        self.tab_bak.datasources_changed.connect(self.tab_cmp.refresh_datasources)

        self.tabs.addTab(self.tab_ds, "数据源管理")
        self.tabs.addTab(self.tab_bak, "版本备份与增量导出")
        self.tabs.addTab(self.tab_cmp, "跨库结构与数据对比")
        layout.addWidget(self.tabs)
