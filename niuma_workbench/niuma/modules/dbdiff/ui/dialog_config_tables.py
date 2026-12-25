"""弹窗：从某个数据源/Schema 中选择表，加入跨库备份配置。"""

from __future__ import annotations

from typing import Dict, List, Optional, Set, Tuple

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from niuma.modules.dbdiff.core.db_client import DBClient
from niuma.modules.dbdiff.core.models import BackupConfigItem, DataSourceConfig
from niuma.modules.dbdiff.ui.schema_combo import populate_schema_combo
from niuma.ui.theme import mark_kind, polish_combo
from niuma.ui.worker_threads import WorkerThread


class AddConfigTablesDialog(QDialog):
    """选择单个数据源/Schema 下的表加入跨库配置。"""

    def __init__(
        self,
        datasources: List[DataSourceConfig],
        existing_keys: Set[Tuple[int, str, str]],
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("添加表到备份配置")
        self.resize(900, 640)
        self._datasources = datasources
        self._existing_keys = set(existing_keys)
        self._selected: Dict[Tuple[int, str, str], BackupConfigItem] = {}
        self._tables: List[Tuple[str, str]] = []
        self._schema_worker: Optional[WorkerThread] = None
        self._table_worker: Optional[WorkerThread] = None
        self._loading = False
        self._result: List[BackupConfigItem] = []

        self._build_ui()
        self._populate_datasources()

    # ------------------------------------------------------------------
    # UI
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 14)
        root.setSpacing(10)

        tip = QLabel(
            "选择数据源和 Schema，勾选要加入配置的表。可以切换到其他库继续勾选，"
            "已勾选的表会保留；配置中已有的表显示为灰色勾选。"
        )
        tip.setWordWrap(True)
        tip.setObjectName("muted")
        root.addWidget(tip)

        sel_row = QHBoxLayout()
        sel_row.setSpacing(8)
        sel_row.addWidget(QLabel("数据源："))
        self.cb_ds = QComboBox()
        self.cb_ds.currentIndexChanged.connect(self._on_ds_changed)
        polish_combo(self.cb_ds, 12)
        sel_row.addWidget(self.cb_ds, 3)
        sel_row.addWidget(QLabel("Schema："))
        self.cb_schema = QComboBox()
        self.cb_schema.currentIndexChanged.connect(self._on_schema_changed)
        polish_combo(self.cb_schema, 8)
        sel_row.addWidget(self.cb_schema, 2)
        self.btn_refresh = QPushButton("刷新表列表")
        self.btn_refresh.clicked.connect(self._refresh_tables)
        sel_row.addWidget(self.btn_refresh)
        root.addLayout(sel_row)

        self.lbl_status = QLabel("请选择数据源和 Schema。")
        self.lbl_status.setObjectName("muted")
        root.addWidget(self.lbl_status)

        filter_row = QHBoxLayout()
        filter_row.setSpacing(8)
        self.ed_filter = QLineEdit()
        self.ed_filter.setPlaceholderText("按表名关键字过滤...")
        self.ed_filter.textChanged.connect(self._apply_filter)
        filter_row.addWidget(self.ed_filter, 3)
        btn_all = QPushButton("全选")
        btn_none = QPushButton("取消全选")
        mark_kind(btn_all, "ghost")
        mark_kind(btn_none, "ghost")
        btn_all.clicked.connect(lambda: self._toggle_all(True))
        btn_none.clicked.connect(lambda: self._toggle_all(False))
        self.lbl_selected = QLabel("新选 0 张")
        self.lbl_selected.setObjectName("muted")
        filter_row.addWidget(btn_all)
        filter_row.addWidget(btn_none)
        filter_row.addWidget(self.lbl_selected)
        filter_row.addStretch()
        root.addLayout(filter_row)

        self.tbl_tables = QTableWidget(0, 3)
        self.tbl_tables.setHorizontalHeaderLabels(["选择", "表名", "表注释"])
        self.tbl_tables.setAlternatingRowColors(True)
        self.tbl_tables.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.tbl_tables.verticalHeader().setVisible(False)
        self.tbl_tables.setShowGrid(False)
        self.tbl_tables.horizontalHeader().setSectionResizeMode(
            0, QHeaderView.ResizeMode.ResizeToContents
        )
        self.tbl_tables.horizontalHeader().setSectionResizeMode(
            1, QHeaderView.ResizeMode.Stretch
        )
        self.tbl_tables.horizontalHeader().setSectionResizeMode(
            2, QHeaderView.ResizeMode.Stretch
        )
        self.tbl_tables.itemChanged.connect(self._on_item_changed)
        root.addWidget(self.tbl_tables, 1)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        btn_row.addStretch()
        btn_cancel = QPushButton("取消")
        btn_cancel.clicked.connect(self.reject)
        btn_add = QPushButton("添加选中表")
        mark_kind(btn_add, "primary")
        btn_add.clicked.connect(self._on_add)
        btn_row.addWidget(btn_cancel)
        btn_row.addWidget(btn_add)
        root.addLayout(btn_row)

    def _populate_datasources(self) -> None:
        self.cb_ds.blockSignals(True)
        self.cb_ds.clear()
        for ds in self._datasources:
            self.cb_ds.addItem(f"[{ds.db_type}] {ds.conn_name}", ds.id)
        self.cb_ds.blockSignals(False)
        if self._datasources:
            self.cb_ds.setCurrentIndex(0)
        self._on_ds_changed()

    # ------------------------------------------------------------------
    # 数据加载
    # ------------------------------------------------------------------
    def _current_ds(self) -> Optional[DataSourceConfig]:
        ds_id = self.cb_ds.currentData()
        for ds in self._datasources:
            if ds.id == ds_id:
                return ds
        return None

    def _on_ds_changed(self) -> None:
        self.cb_schema.blockSignals(True)
        self.cb_schema.clear()
        self.cb_schema.blockSignals(False)
        self._tables = []
        self._apply_filter()
        self.lbl_status.setText("正在加载 Schema...")
        ds = self._current_ds()
        if not ds:
            self.lbl_status.setText("请选择数据源。")
            return
        preferred = ""
        for key in self._existing_keys:
            if key[0] == ds.id:
                preferred = key[1]
                break
        preferred = preferred or ds.default_schema

        def _load() -> List[str]:
            with DBClient(ds) as client:
                return client.list_schemas()

        worker = WorkerThread(_load)
        worker.finished_signal.connect(
            lambda schemas, ds_id=ds.id, pref=preferred, dbn=ds.db_or_service: self._on_schemas_loaded(
                ds_id, schemas, pref, dbn
            )
        )
        worker.error_signal.connect(self._on_schemas_error)
        self._schema_worker = worker
        worker.start()

    def _on_schemas_loaded(
        self,
        ds_id: int,
        schemas: List[str],
        preferred: str,
        db_name: str = "",
    ) -> None:
        if self.cb_ds.currentData() != ds_id:
            return
        self.cb_schema.blockSignals(True)
        populate_schema_combo(self.cb_schema, schemas, preferred, db_name)
        self.cb_schema.blockSignals(False)
        if not schemas:
            self.lbl_status.setText("该数据源没有可用 Schema。")
            return
        self._refresh_tables()

    def _on_schemas_error(self, err_info: tuple) -> None:
        self.lbl_status.setText("加载 Schema 失败。")
        QMessageBox.critical(self, "错误", f"加载 Schema 失败：{err_info[0]}")

    def _on_schema_changed(self) -> None:
        self._tables = []
        self._apply_filter()
        if self.cb_schema.currentText().strip():
            self._refresh_tables()

    def _refresh_tables(self) -> None:
        ds = self._current_ds()
        schema = self.cb_schema.currentText().strip()
        if not ds or not schema:
            self.lbl_status.setText("请选择数据源和 Schema。")
            return
        self.btn_refresh.setEnabled(False)
        self.lbl_status.setText(f"正在加载 {ds.conn_name}.{schema} 表列表...")

        def _load() -> List[Tuple[str, str]]:
            with DBClient(ds) as client:
                return client.list_tables(schema)

        worker = WorkerThread(_load)
        worker.finished_signal.connect(
            lambda tables, ds_id=ds.id, sch=schema: self._on_tables_loaded(
                ds_id, sch, tables
            )
        )
        worker.error_signal.connect(self._on_tables_error)
        self._table_worker = worker
        worker.start()

    def _on_tables_loaded(
        self, ds_id: int, schema: str, tables: List[Tuple[str, str]]
    ) -> None:
        self.btn_refresh.setEnabled(True)
        if (
            self.cb_ds.currentData() != ds_id
            or self.cb_schema.currentText().strip() != schema
        ):
            return
        self._tables = tables
        self._apply_filter()
        self.lbl_status.setText(
            f"表列表已加载，共 {len(tables)} 张表；配置中已有的表显示为灰色勾选。"
        )

    def _on_tables_error(self, err_info: tuple) -> None:
        self.btn_refresh.setEnabled(True)
        self.lbl_status.setText("加载表列表失败。")
        QMessageBox.critical(self, "错误", f"加载表列表失败：{err_info[0]}")

    # ------------------------------------------------------------------
    # 勾选与过滤
    # ------------------------------------------------------------------
    def _key_for(self, table_name: str) -> Tuple[int, str, str]:
        return (
            int(self.cb_ds.currentData()),
            self.cb_schema.currentText().strip().upper(),
            table_name.upper(),
        )

    def _apply_filter(self) -> None:
        ds = self._current_ds()
        schema = self.cb_schema.currentText().strip()
        keyword = self.ed_filter.text().strip().upper()
        self._loading = True
        self.tbl_tables.blockSignals(True)
        self.tbl_tables.setRowCount(0)
        if ds and schema:
            for name, comment in self._tables:
                if keyword and keyword not in name.upper():
                    continue
                row = self.tbl_tables.rowCount()
                self.tbl_tables.insertRow(row)
                key = (int(ds.id), schema.upper(), name.upper())
                already = key in self._existing_keys
                chk = QTableWidgetItem()
                if already:
                    chk.setFlags(Qt.ItemFlag.ItemIsEnabled)
                    chk.setCheckState(Qt.CheckState.Checked)
                    chk.setToolTip("已在配置中")
                else:
                    chk.setFlags(
                        Qt.ItemFlag.ItemIsUserCheckable
                        | Qt.ItemFlag.ItemIsEnabled
                    )
                    chk.setCheckState(
                        Qt.CheckState.Checked
                        if key in self._selected
                        else Qt.CheckState.Unchecked
                    )
                self.tbl_tables.setItem(row, 0, chk)
                self.tbl_tables.setItem(row, 1, QTableWidgetItem(name))
                self.tbl_tables.setItem(
                    row, 2, QTableWidgetItem(comment or "")
                )
        self.tbl_tables.blockSignals(False)
        self._loading = False
        self._update_count()

    def _toggle_all(self, checked: bool) -> None:
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        self.tbl_tables.blockSignals(True)
        for row in range(self.tbl_tables.rowCount()):
            item = self.tbl_tables.item(row, 0)
            name_item = self.tbl_tables.item(row, 1)
            if item is None or name_item is None:
                continue
            if not (item.flags() & Qt.ItemFlag.ItemIsUserCheckable):
                continue
            item.setCheckState(state)
            key = self._key_for(name_item.text())
            if checked:
                self._selected.setdefault(
                    key,
                    BackupConfigItem(
                        datasource_id=key[0],
                        schema_name=self.cb_schema.currentText().strip(),
                        table_name=name_item.text(),
                    ),
                )
            else:
                self._selected.pop(key, None)
        self.tbl_tables.blockSignals(False)
        self._update_count()

    def _on_item_changed(self, item: QTableWidgetItem) -> None:
        if self._loading or item.column() != 0:
            return
        name_item = self.tbl_tables.item(item.row(), 1)
        if name_item is None:
            return
        key = self._key_for(name_item.text())
        if item.checkState() == Qt.CheckState.Checked:
            self._selected[key] = BackupConfigItem(
                datasource_id=key[0],
                schema_name=self.cb_schema.currentText().strip(),
                table_name=name_item.text(),
            )
        else:
            self._selected.pop(key, None)
        self._update_count()

    def _update_count(self) -> None:
        self.lbl_selected.setText(f"新选 {len(self._selected)} 张")

    # ------------------------------------------------------------------
    # 结果
    # ------------------------------------------------------------------
    def _on_add(self) -> None:
        if not self._selected:
            QMessageBox.information(
                self, "提示", "请至少勾选一张尚未加入配置的表。"
            )
            return
        self._result = list(self._selected.values())
        self.accept()

    def selected_items(self) -> List[BackupConfigItem]:
        return self._result

    def done(self, result: int) -> None:
        for worker in (self._schema_worker, self._table_worker):
            if worker is not None and worker.isRunning():
                worker.wait(3000)
        super().done(result)
