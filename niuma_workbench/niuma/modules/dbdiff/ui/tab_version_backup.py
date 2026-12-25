"""页面 2：版本备份与增量导出（子 Tab 切换：按表快照备份 / 整库独立备份并自动注册数据源）。"""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Dict, List, Optional, Set, Tuple

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from niuma.modules.dbdiff.config.local_store import LocalStore
from niuma.modules.dbdiff.core.backup_manager import BackupManager
from niuma.modules.dbdiff.core.data_diff_engine import diff_table_data
from niuma.modules.dbdiff.core.db_client import DBClient
from niuma.modules.dbdiff.core.export_builder import (
    build_fk_ordered_dml_script,
    order_tables_by_foreign_keys,
    split_act_export_groups,
)
from niuma.modules.dbdiff.core.models import (
    BackupConfigItem,
    BackupTableConfigSummary,
    BackupVersionRecord,
    BackupVersionSummary,
    DataDiffResult,
    DataSourceConfig,
    MissingPrimaryKeyException,
)
from niuma.modules.dbdiff.core.sql_serializer import build_sql_filename
from niuma.modules.dbdiff.ui.dialog_config_tables import AddConfigTablesDialog
from niuma.modules.dbdiff.ui.dialog_pk_selector import PrimaryKeySelectorDialog
from niuma.modules.dbdiff.ui.schema_combo import populate_schema_combo
from niuma.ui.theme import GOLD, GREEN, TEXT_MUTED, mark_kind, polish_combo
from niuma.ui.worker_threads import SqlSyntaxHighlighter, WorkerThread

TAB_TABLE_BACKUP = 0
TAB_TABLE_CONFIG = 1
TAB_FULL_BACKUP = 2


def _polish_table(table: QTableWidget) -> None:
    """统一表格观感：斑马纹、整行选中、隐藏行号、去掉网格线。"""
    table.setAlternatingRowColors(True)
    table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    table.verticalHeader().setVisible(False)
    table.setShowGrid(False)
    table.setWordWrap(False)


class _AutoHeightScrollArea(QScrollArea):
    """默认撑满视口高度；窗口过矮时按页面最小高度出现纵向滚动。"""

    def resizeEvent(self, event) -> None:
        page = self.widget()
        if page is not None:
            page.setMaximumHeight(
                max(self.viewport().height(), page.minimumHeight())
            )
        super().resizeEvent(event)


class VersionBackupTab(QWidget):
    """版本快照备份与增量 SQL 导出页面。

    子 Tab：
    1. 按表快照备份与增量导出（手选表 + 按已存配置一键备份）
    2. 备份表配置（一份配置可跨多个数据源/Schema 选表）
    3. 整库独立备份（用于跨库对比）
    """

    datasources_changed = Signal()

    def __init__(
        self,
        store: LocalStore,
        log_fn: Callable[[str, str], None],
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.store = store
        self.log_fn = log_fn
        self.backup_mgr = BackupManager(store)

        self._datasources: List[DataSourceConfig] = []
        self._all_tables: List[Tuple[str, str]] = []
        self._full_schema_tables: List[Tuple[str, str]] = []
        self._versions: List[BackupVersionSummary] = []
        self._version_records: List[BackupVersionRecord] = []
        self._diff_results: Dict[str, DataDiffResult] = {}
        self._custom_pk_map: Dict[str, List[str]] = {}
        self._worker: Optional[WorkerThread] = None
        self._table_list_context: Optional[Tuple[int, str]] = None
        self._table_list_config: Set[str] = set()
        self._backup_configs: List[BackupTableConfigSummary] = []

        # 跨库备份表配置 Tab 的状态
        self._cfg_configs: List[BackupTableConfigSummary] = []
        self._cfg_current_id: Optional[int] = None
        self._cfg_items: Dict[Tuple[int, str, str], BackupConfigItem] = {}
        self._active_config_backup_label = ""
        # 删除版本前记录其涉及的整库备份 Schema，删除后询问是否清理空库
        self._pending_empty_backup_schemas: Dict[str, int] = {}

        self._init_ui()
        self.refresh_datasources()

    def _init_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        self.sub_tabs = QTabWidget()
        root.addWidget(self.sub_tabs)

        self.sub_tabs.addTab(
            self._wrap_scroll(self._build_table_backup_tab()),
            "按表快照备份与增量导出",
        )
        self.sub_tabs.addTab(
            self._wrap_scroll(self._build_table_config_tab()),
            "备份表配置（多版本）",
        )
        self.sub_tabs.addTab(
            self._wrap_scroll(self._build_full_schema_backup_tab()),
            "整库独立备份（用于跨库对比）",
        )

        for combo, chars in (
            (self.cb_bak_ds, 12),
            (self.cb_bak_schema, 8),
            (self.cb_config, 18),
            (self.cb_cmp_ds, 12),
            (self.cb_versions, 18),
            (self.cb_full_ds, 12),
            (self.cb_full_schema, 8),
        ):
            polish_combo(combo, chars)
        self.cb_versions.setMinimumWidth(280)

    @staticmethod
    def _wrap_scroll(page: QWidget) -> QScrollArea:
        """窗口较矮时页面纵向滚动，避免表格被压扁。"""
        page.setMinimumHeight(580)
        page.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Ignored)
        scroll = _AutoHeightScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(page)
        return scroll

    # ==================================================================
    # 子 Tab 1：按表快照备份与增量 SQL 导出
    # ==================================================================
    def _build_table_backup_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)
        splitter = QSplitter(Qt.Orientation.Vertical)
        layout.addWidget(splitter)

        # 上半区：创建表快照备份
        top_box = QGroupBox("创建表级版本快照备份")
        top_layout = QVBoxLayout(top_box)
        top_layout.setContentsMargins(14, 16, 14, 10)
        top_layout.setSpacing(8)

        row1 = QHBoxLayout()
        row1.setSpacing(8)
        row1.addWidget(QLabel("数据源："))
        self.cb_bak_ds = QComboBox()
        self.cb_bak_ds.currentIndexChanged.connect(self._on_bak_ds_changed)
        row1.addWidget(self.cb_bak_ds, 3)

        row1.addWidget(QLabel("Schema："))
        self.cb_bak_schema = QComboBox()
        self.cb_bak_schema.currentIndexChanged.connect(self._on_bak_schema_changed)
        row1.addWidget(self.cb_bak_schema, 2)

        self.btn_refresh_tables = QPushButton("刷新表列表")
        self.btn_refresh_tables.clicked.connect(self._on_refresh_tables)
        row1.addWidget(self.btn_refresh_tables)
        top_layout.addLayout(row1)

        sel_bar = QHBoxLayout()
        sel_bar.setSpacing(8)
        self.ed_table_filter = QLineEdit()
        self.ed_table_filter.setPlaceholderText("按表名关键字过滤...")
        self.ed_table_filter.textChanged.connect(self._apply_table_filter)
        sel_bar.addWidget(self.ed_table_filter, 3)

        btn_all = QPushButton("全选")
        btn_none = QPushButton("取消全选")
        mark_kind(btn_all, "ghost")
        mark_kind(btn_none, "ghost")
        btn_all.clicked.connect(lambda: self._toggle_all_tables(True))
        btn_none.clicked.connect(lambda: self._toggle_all_tables(False))
        self.lbl_selected_count = QLabel("已选表：0 张")
        self.lbl_selected_count.setObjectName("muted")
        sel_bar.addWidget(btn_all)
        sel_bar.addWidget(btn_none)
        sel_bar.addWidget(self.lbl_selected_count)
        sel_bar.addStretch()
        top_layout.addLayout(sel_bar)

        self.tbl_backup_src = QTableWidget(0, 3)
        self.tbl_backup_src.setHorizontalHeaderLabels(["选择", "表名", "表注释"])
        _polish_table(self.tbl_backup_src)
        self.tbl_backup_src.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl_backup_src.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.tbl_backup_src.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.tbl_backup_src.itemChanged.connect(self._update_selected_count)
        top_layout.addWidget(self.tbl_backup_src)

        config_row = QHBoxLayout()
        config_row.setSpacing(8)
        config_row.addWidget(QLabel("备份配置："))
        self.cb_config = QComboBox()
        self.cb_config.setMinimumWidth(260)
        self.cb_config.currentIndexChanged.connect(self._on_config_selection_changed)
        config_row.addWidget(self.cb_config, 3)
        self.btn_run_config_backup = QPushButton("一键备份该配置")
        self.btn_run_config_backup.setToolTip(
            "按所选配置中的表清单执行备份，使用下方版本号与备注"
        )
        self.btn_run_config_backup.clicked.connect(self._on_run_configured_backup)
        config_row.addWidget(self.btn_run_config_backup)
        self.btn_manage_config = QPushButton("管理配置...")
        mark_kind(self.btn_manage_config, "ghost")
        self.btn_manage_config.clicked.connect(self._goto_manage_config)
        config_row.addWidget(self.btn_manage_config)
        config_row.addStretch()
        top_layout.addLayout(config_row)

        bak_bottom = QHBoxLayout()
        bak_bottom.setSpacing(8)
        bak_bottom.addWidget(QLabel("版本号："))
        self.ed_version = QLineEdit()
        self.ed_version.setText(f"v1.0_{datetime.now().strftime('%Y%m%d_%H%M')}")
        bak_bottom.addWidget(self.ed_version, 2)

        bak_bottom.addWidget(QLabel("备注："))
        self.ed_remark = QLineEdit()
        self.ed_remark.setPlaceholderText("可选备份说明")
        bak_bottom.addWidget(self.ed_remark, 2)

        self.rb_overwrite = QRadioButton("覆盖同名备份")
        self.rb_skip = QRadioButton("跳过已存在")
        self.rb_overwrite.setChecked(True)
        grp = QButtonGroup(self)
        grp.addButton(self.rb_overwrite)
        grp.addButton(self.rb_skip)
        bak_bottom.addWidget(self.rb_overwrite)
        bak_bottom.addWidget(self.rb_skip)

        self.btn_run_backup = QPushButton("备份勾选的表")
        mark_kind(self.btn_run_backup, "primary")
        self.btn_run_backup.clicked.connect(self._on_run_table_backup)
        bak_bottom.addWidget(self.btn_run_backup)
        top_layout.addLayout(bak_bottom)

        splitter.addWidget(top_box)

        # 下半区：基于历史版本对比导出增量 SQL
        bot_box = QGroupBox("基于历史版本对比导出增量 SQL")
        bot_layout = QVBoxLayout(bot_box)
        bot_layout.setContentsMargins(14, 16, 14, 10)
        bot_layout.setSpacing(8)

        v_row = QHBoxLayout()
        v_row.setSpacing(8)
        v_row.addWidget(QLabel("数据源："))
        self.cb_cmp_ds = QComboBox()
        self.cb_cmp_ds.currentIndexChanged.connect(self._on_cmp_ds_changed)
        v_row.addWidget(self.cb_cmp_ds, 2)

        v_row.addWidget(QLabel("历史版本："))
        self.cb_versions = QComboBox()
        self.cb_versions.currentIndexChanged.connect(self._on_version_changed)
        v_row.addWidget(self.cb_versions, 3)

        self.btn_del_version = QPushButton("删除版本 ▾")
        mark_kind(self.btn_del_version, "danger")
        self.btn_del_version.setToolTip(
            "可仅删除当前数据源的该版本，或跨所有数据源删除同名版本"
        )
        self.menu_del_version = QMenu(self.btn_del_version)
        self.act_delete_current = self.menu_del_version.addAction(
            "仅删除当前数据源的这个版本"
        )
        self.act_delete_cross = self.menu_del_version.addAction(
            "跨所有数据源删除同名版本"
        )
        self.act_delete_current.triggered.connect(
            self._on_delete_version_current
        )
        self.act_delete_cross.triggered.connect(self._on_delete_version_cross)
        self.btn_del_version.setMenu(self.menu_del_version)
        v_row.addWidget(self.btn_del_version)
        bot_layout.addLayout(v_row)

        self.tbl_diff_preview = QTableWidget(0, 9)
        self.tbl_diff_preview.setHorizontalHeaderLabels([
            "导出", "原始表名", "备份表名", "备份行数", "最新行数",
            "INSERT", "UPDATE", "DELETE", "状态",
        ])
        _polish_table(self.tbl_diff_preview)
        self.tbl_diff_preview.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.tbl_diff_preview.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.tbl_diff_preview.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        bot_layout.addWidget(self.tbl_diff_preview)

        act_row = QHBoxLayout()
        act_row.setSpacing(8)
        self.btn_run_compare = QPushButton("开始对比")
        self.btn_preview_sql = QPushButton("预览增量 SQL")
        mark_kind(self.btn_run_compare, "primary")

        act_row.addWidget(self.btn_run_compare)
        act_row.addWidget(self.btn_preview_sql)
        act_row.addSpacing(12)
        act_row.addWidget(QLabel("文件前缀："))
        self.ed_export_prefix = QLineEdit("V0.0.1")
        self.ed_export_prefix.setFixedWidth(72)
        act_row.addWidget(self.ed_export_prefix)

        act_row.addWidget(QLabel("导出版本号："))
        self.ed_export_ver = QLineEdit(datetime.now().strftime("%Y%m%d"))
        self.ed_export_ver.setFixedWidth(100)
        self.ed_export_ver.setPlaceholderText("例如 20261130")
        act_row.addWidget(self.ed_export_ver)
        act_row.addStretch()

        self.btn_export_single = QPushButton("导出单个 .sql")
        self.btn_export_multi = QPushButton("按表拆分 .sql")
        self.btn_run_compare.clicked.connect(self._on_run_compare)
        self.btn_preview_sql.clicked.connect(self._on_preview_sql)
        self.btn_export_single.clicked.connect(self._on_export_single)
        self.btn_export_multi.clicked.connect(self._on_export_multi)
        act_row.addWidget(self.btn_export_single)
        act_row.addWidget(self.btn_export_multi)
        bot_layout.addLayout(act_row)

        splitter.addWidget(bot_box)
        splitter.setSizes([340, 340])
        return page

    # ==================================================================
    # 子 Tab 2：多版本备份表配置
    # ==================================================================
    def _build_table_config_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)

        tip = QLabel(
            "说明：一份配置可以包含多个数据源/Schema 的表。点击「添加表...」从不同库中选择，"
            "一键备份时按配置中的库分组执行。"
        )
        tip.setWordWrap(True)
        tip.setObjectName("muted")
        layout.addWidget(tip)

        content_row = QHBoxLayout()
        content_row.setSpacing(10)
        layout.addLayout(content_row, 1)

        cfg_box = QGroupBox("已保存的备份配置")
        cfg_box.setMinimumWidth(330)
        cfg_layout = QVBoxLayout(cfg_box)
        cfg_layout.setContentsMargins(14, 16, 14, 10)
        cfg_layout.setSpacing(8)

        self.tbl_cfg_list = QTableWidget(0, 3)
        self.tbl_cfg_list.setHorizontalHeaderLabels(
            ["配置名称", "表 / 库", "更新时间"]
        )
        _polish_table(self.tbl_cfg_list)
        self.tbl_cfg_list.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection
        )
        self.tbl_cfg_list.setEditTriggers(
            QAbstractItemView.EditTrigger.NoEditTriggers
        )
        self.tbl_cfg_list.horizontalHeader().setSectionResizeMode(
            0, QHeaderView.ResizeMode.Stretch
        )
        self.tbl_cfg_list.horizontalHeader().setSectionResizeMode(
            1, QHeaderView.ResizeMode.ResizeToContents
        )
        self.tbl_cfg_list.horizontalHeader().setSectionResizeMode(
            2, QHeaderView.ResizeMode.ResizeToContents
        )
        self.tbl_cfg_list.itemSelectionChanged.connect(self._on_cfg_list_selected)
        cfg_layout.addWidget(self.tbl_cfg_list, 1)

        self.lbl_cfg_list_status = QLabel("")
        self.lbl_cfg_list_status.setObjectName("muted")
        cfg_layout.addWidget(self.lbl_cfg_list_status)

        cfg_btn_row = QHBoxLayout()
        cfg_btn_row.setSpacing(8)
        self.btn_cfg_new = QPushButton("新建配置")
        self.btn_cfg_new.clicked.connect(self._on_cfg_new)
        self.btn_cfg_delete = QPushButton("删除当前配置")
        mark_kind(self.btn_cfg_delete, "danger")
        self.btn_cfg_delete.clicked.connect(self._on_cfg_delete)
        cfg_btn_row.addWidget(self.btn_cfg_new)
        cfg_btn_row.addWidget(self.btn_cfg_delete)
        cfg_btn_row.addStretch()
        cfg_layout.addLayout(cfg_btn_row)
        content_row.addWidget(cfg_box, 3)

        edit_box = QGroupBox("配置内容编辑")
        edit_box.setMinimumWidth(560)
        edit_layout = QVBoxLayout(edit_box)
        edit_layout.setContentsMargins(14, 14, 14, 10)
        edit_layout.setSpacing(6)

        name_row = QHBoxLayout()
        name_row.setSpacing(8)
        lbl_name = QLabel("配置名称：")
        lbl_name.setFixedWidth(72)
        name_row.addWidget(lbl_name)
        self.ed_cfg_name = QLineEdit()
        self.ed_cfg_name.setPlaceholderText(
            "例如：v1 跨库全量 / v2 核心表"
        )
        name_row.addWidget(self.ed_cfg_name, 1)
        edit_layout.addLayout(name_row)

        remark_row = QHBoxLayout()
        remark_row.setSpacing(8)
        lbl_remark = QLabel("备注：")
        lbl_remark.setFixedWidth(72)
        remark_row.addWidget(lbl_remark)
        self.ed_cfg_remark = QLineEdit()
        self.ed_cfg_remark.setPlaceholderText("可选配置说明")
        remark_row.addWidget(self.ed_cfg_remark, 1)
        edit_layout.addLayout(remark_row)

        items_header = QHBoxLayout()
        items_title = QLabel("配置内表清单（跨库）")
        items_title.setObjectName("sectionTitle")
        self.lbl_cfg_counts = QLabel("0 张表 / 0 个库")
        self.lbl_cfg_counts.setObjectName("muted")
        items_header.addWidget(items_title)
        items_header.addStretch()
        items_header.addWidget(self.lbl_cfg_counts)
        edit_layout.addLayout(items_header)

        self.tbl_cfg_items = QTableWidget(0, 3)
        self.tbl_cfg_items.setHorizontalHeaderLabels(
            ["数据源", "Schema", "表名"]
        )
        _polish_table(self.tbl_cfg_items)
        self.tbl_cfg_items.setSelectionMode(
            QAbstractItemView.SelectionMode.ExtendedSelection
        )
        self.tbl_cfg_items.setEditTriggers(
            QAbstractItemView.EditTrigger.NoEditTriggers
        )
        self.tbl_cfg_items.horizontalHeader().setSectionResizeMode(
            0, QHeaderView.ResizeMode.Stretch
        )
        self.tbl_cfg_items.horizontalHeader().setSectionResizeMode(
            1, QHeaderView.ResizeMode.Stretch
        )
        self.tbl_cfg_items.horizontalHeader().setSectionResizeMode(
            2, QHeaderView.ResizeMode.Stretch
        )
        edit_layout.addWidget(self.tbl_cfg_items, 1)

        edit_btn_row = QHBoxLayout()
        edit_btn_row.setSpacing(8)
        self.btn_cfg_add_tables = QPushButton("添加表...")
        mark_kind(self.btn_cfg_add_tables, "primary")
        self.btn_cfg_add_tables.setToolTip(
            "从任意数据源/Schema 中勾选表加入当前配置"
        )
        self.btn_cfg_add_tables.clicked.connect(self._on_cfg_add_tables)
        self.btn_cfg_remove = QPushButton("移除选中表")
        mark_kind(self.btn_cfg_remove, "danger")
        self.btn_cfg_remove.clicked.connect(self._on_cfg_remove_items)
        self.btn_cfg_clear_items = QPushButton("清空表清单")
        mark_kind(self.btn_cfg_clear_items, "danger")
        self.btn_cfg_clear_items.clicked.connect(self._on_cfg_clear_items)
        self.btn_cfg_save_new = QPushButton("保存为新配置")
        mark_kind(self.btn_cfg_save_new, "primary")
        self.btn_cfg_save_new.setToolTip(
            "用当前名称和表清单新建一份配置，从而保留多个版本"
        )
        self.btn_cfg_save_new.clicked.connect(self._on_cfg_save_new)
        self.btn_cfg_update = QPushButton("更新当前配置")
        self.btn_cfg_update.setToolTip("覆盖选中配置的名称、备注和表清单")
        self.btn_cfg_update.clicked.connect(self._on_cfg_update)
        edit_btn_row.addWidget(self.btn_cfg_add_tables)
        edit_btn_row.addWidget(self.btn_cfg_remove)
        edit_btn_row.addWidget(self.btn_cfg_clear_items)
        edit_btn_row.addStretch()
        edit_btn_row.addWidget(self.btn_cfg_save_new)
        edit_btn_row.addWidget(self.btn_cfg_update)
        edit_layout.addLayout(edit_btn_row)
        content_row.addWidget(edit_box, 5)

        self._update_cfg_button_states()
        self._update_cfg_counts()
        return page

    # ==================================================================
    # 子 Tab 3：整库独立备份（自动注册为数据源，供跨库对比选用）
    # ==================================================================
    def _build_full_schema_backup_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)

        tip = QLabel(
            "说明：整库独立备份会在当前数据库中创建一个新的独立备份库/Schema（复制全量表结构、主键与数据），"
            "并自动添加到「数据源管理」。备份完成后，可在「3. 跨库结构与数据对比」中直接选择该备份库进行对比。"
        )
        tip.setWordWrap(True)
        tip.setObjectName("muted")
        layout.addWidget(tip)

        cfg_box = QGroupBox("整库备份配置")
        cfg_layout = QVBoxLayout(cfg_box)
        cfg_layout.setContentsMargins(14, 16, 14, 10)
        cfg_layout.setSpacing(8)

        row1 = QHBoxLayout()
        row1.setSpacing(8)
        row1.addWidget(QLabel("待备份数据源："))
        self.cb_full_ds = QComboBox()
        self.cb_full_ds.currentIndexChanged.connect(self._on_full_ds_changed)
        row1.addWidget(self.cb_full_ds, 2)

        row1.addWidget(QLabel("待备份 Schema："))
        self.cb_full_schema = QComboBox()
        row1.addWidget(self.cb_full_schema, 2)

        self.btn_scan_full = QPushButton("扫描库内表清单")
        self.btn_scan_full.clicked.connect(self._on_scan_full_tables)
        row1.addWidget(self.btn_scan_full)
        cfg_layout.addLayout(row1)

        self.lbl_full_count = QLabel("待备份表清单（未扫描时默认备份当前 Schema 下的全部表）：")
        self.lbl_full_count.setObjectName("muted")
        cfg_layout.addWidget(self.lbl_full_count)

        self.tbl_full_preview = QTableWidget(0, 2)
        self.tbl_full_preview.setHorizontalHeaderLabels(["表名", "表注释"])
        _polish_table(self.tbl_full_preview)
        self.tbl_full_preview.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tbl_full_preview.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        cfg_layout.addWidget(self.tbl_full_preview)

        row2 = QHBoxLayout()
        row2.setSpacing(8)
        row2.addWidget(QLabel("备份版本号："))
        self.ed_full_version = QLineEdit()
        self.ed_full_version.setText(f"full_{datetime.now().strftime('%Y%m%d_%H%M')}")
        row2.addWidget(self.ed_full_version, 2)

        row2.addWidget(QLabel("备注："))
        self.ed_full_remark = QLineEdit()
        self.ed_full_remark.setPlaceholderText("可选整库备份说明")
        row2.addWidget(self.ed_full_remark, 2)

        self.rb_full_overwrite = QRadioButton("覆盖同名表")
        self.rb_full_skip = QRadioButton("跳过已存在")
        self.rb_full_overwrite.setChecked(True)
        full_grp = QButtonGroup(self)
        full_grp.addButton(self.rb_full_overwrite)
        full_grp.addButton(self.rb_full_skip)
        row2.addWidget(self.rb_full_overwrite)
        row2.addWidget(self.rb_full_skip)

        self.btn_run_full_backup = QPushButton("一键整库备份并添加到数据源")
        mark_kind(self.btn_run_full_backup, "primary")
        self.btn_run_full_backup.clicked.connect(self._on_run_full_backup)
        row2.addWidget(self.btn_run_full_backup)
        cfg_layout.addLayout(row2)

        layout.addWidget(cfg_box, 3)

        reg_box = QGroupBox("已自动注册的备份数据源（可直接用于跨库结构对比）")
        reg_layout = QVBoxLayout(reg_box)
        reg_layout.setContentsMargins(14, 16, 14, 10)
        reg_layout.setSpacing(8)

        self.tbl_backup_ds_list = QTableWidget(0, 4)
        self.tbl_backup_ds_list.setHorizontalHeaderLabels(["连接名称", "数据库类型", "备份 Schema", "主机"])
        _polish_table(self.tbl_backup_ds_list)
        self.tbl_backup_ds_list.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tbl_backup_ds_list.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl_backup_ds_list.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.tbl_backup_ds_list.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        reg_layout.addWidget(self.tbl_backup_ds_list)

        reg_btn_row = QHBoxLayout()
        self.btn_del_backup_ds = QPushButton("移除选中的备份数据源配置")
        self.btn_del_backup_ds.setToolTip(
            "仅从本地数据源列表移除，不删除数据库中的备份表/库"
        )
        self.btn_del_backup_ds.clicked.connect(self._on_delete_backup_ds)
        self.btn_drop_backup_schema = QPushButton("删除备份库/Schema...")
        mark_kind(self.btn_drop_backup_schema, "danger")
        self.btn_drop_backup_schema.setToolTip(
            "永久删除整库备份创建的备份库/Schema、版本记录和本地数据源配置"
        )
        self.btn_drop_backup_schema.clicked.connect(
            self._on_drop_backup_schema
        )
        reg_btn_row.addWidget(self.btn_del_backup_ds)
        reg_btn_row.addWidget(self.btn_drop_backup_schema)
        reg_btn_row.addStretch()
        reg_layout.addLayout(reg_btn_row)

        layout.addWidget(reg_box, 2)
        return page

    # ==================================================================
    # 数据源同步与通用辅助
    # ==================================================================
    def refresh_datasources(self) -> None:
        self._datasources = self.store.list_datasources()
        for combo in (
            self.cb_bak_ds,
            self.cb_cmp_ds,
            self.cb_full_ds,
        ):
            prev_id = combo.currentData()
            combo.blockSignals(True)
            combo.clear()
            for ds in self._datasources:
                combo.addItem(f"[{ds.db_type}] {ds.conn_name}", ds.id)
            if prev_id is not None:
                idx = combo.findData(prev_id)
                if idx >= 0:
                    combo.setCurrentIndex(idx)
            combo.blockSignals(False)
        self._on_bak_ds_changed()
        self._on_cmp_ds_changed()
        self._on_full_ds_changed()
        self._refresh_backup_ds_table()
        self._refresh_cfg_config_list()
        if (
            self._cfg_current_id is None
            and self._cfg_configs
            and self.tbl_cfg_list.rowCount() > 0
        ):
            self.tbl_cfg_list.selectRow(0)
        self._refresh_backup_config_combo()

    def _refresh_backup_ds_table(self) -> None:
        self.tbl_backup_ds_list.setRowCount(0)
        backup_dss = [
            ds for ds in self._datasources
            if ds.conn_name.startswith("[备份] ") or bool(ds.default_schema)
        ]
        for ds in backup_dss:
            r = self.tbl_backup_ds_list.rowCount()
            self.tbl_backup_ds_list.insertRow(r)
            item_name = QTableWidgetItem(ds.conn_name)
            item_name.setData(Qt.ItemDataRole.UserRole, ds.id)
            self.tbl_backup_ds_list.setItem(r, 0, item_name)
            self.tbl_backup_ds_list.setItem(r, 1, QTableWidgetItem(ds.db_type))
            self.tbl_backup_ds_list.setItem(
                r, 2, QTableWidgetItem(ds.default_schema or ds.db_or_service)
            )
            self.tbl_backup_ds_list.setItem(r, 3, QTableWidgetItem(f"{ds.host}:{ds.port}"))

    def _get_ds_by_id(self, ds_id: Optional[int]) -> Optional[DataSourceConfig]:
        if ds_id is None:
            return None
        for ds in self._datasources:
            if ds.id == ds_id:
                return ds
        return None

    def _load_schemas_into(
        self,
        ds: Optional[DataSourceConfig],
        combo: QComboBox,
        preferred: str = "",
    ) -> None:
        combo.clear()
        if not ds:
            return

        def _load_schemas() -> List[str]:
            with DBClient(ds) as client:
                return client.list_schemas()

        pref = preferred or ds.default_schema
        db_name = ds.db_or_service
        worker = WorkerThread(_load_schemas)
        worker.finished_signal.connect(
            lambda schemas, c=combo, p=pref, d=db_name, w=worker: self._on_schemas_loaded(
                c, schemas, p, d, w
            )
        )
        worker.error_signal.connect(
            lambda err: self.log_fn("ERROR", f"加载 Schema 失败：{err[0]}")
        )
        setattr(combo, "_schema_worker", worker)
        worker.start()

    def _on_schemas_loaded(
        self,
        combo: QComboBox,
        schemas: List[str],
        preferred: str,
        db_name: str,
        worker: WorkerThread,
    ) -> None:
        """只接受该下拉框最新一次加载结果，避免并发加载互相覆盖。"""
        if getattr(combo, "_schema_worker", None) is not worker:
            return
        self._populate_schemas(combo, schemas, preferred, db_name)

    @staticmethod
    def _populate_schemas(
        combo: QComboBox,
        schemas: List[str],
        preferred: str = "",
        db_name: str = "",
    ) -> None:
        populate_schema_combo(combo, schemas, preferred, db_name)

    # ==================================================================
    # 子 Tab 1 事件处理
    # ==================================================================
    def _current_bak_context(self) -> Tuple[Optional[DataSourceConfig], str]:
        ds = self._get_ds_by_id(self.cb_bak_ds.currentData())
        schema = self.cb_bak_schema.currentText().strip()
        return ds, schema

    def _clear_table_list(self) -> None:
        self._all_tables = []
        self._table_list_context = None
        self._table_list_config = set()
        self.tbl_backup_src.blockSignals(True)
        self.tbl_backup_src.setRowCount(0)
        self.tbl_backup_src.blockSignals(False)
        self._update_selected_count()

    # ------------------------------------------------------------------
    # 备份页：配置选择与数据源切换
    # ------------------------------------------------------------------
    def _current_backup_config(self) -> Optional[BackupTableConfigSummary]:
        config_id = self.cb_config.currentData()
        if config_id is None:
            return None
        for config in self._backup_configs:
            if config.id == config_id:
                return config
        return None

    def _refresh_backup_config_combo(
        self, select_id: Optional[int] = None
    ) -> None:
        """刷新备份页的跨库配置下拉框。"""
        prev_id = (
            select_id if select_id is not None else self.cb_config.currentData()
        )
        self.cb_config.blockSignals(True)
        self.cb_config.clear()
        self._backup_configs = self.store.list_backup_configs()
        if self._backup_configs:
            for config in self._backup_configs:
                self.cb_config.addItem(
                    f"{config.config_name}"
                    f"（{config.table_count} 张表 · "
                    f"{config.datasource_count} 个库）",
                    config.id,
                )
                self.cb_config.setItemData(
                    self.cb_config.count() - 1,
                    f"更新时间：{config.updated_at}\n{config.remark}",
                    Qt.ItemDataRole.ToolTipRole,
                )
            idx = (
                self.cb_config.findData(prev_id)
                if prev_id is not None
                else -1
            )
            self.cb_config.setCurrentIndex(idx if idx >= 0 else 0)
        else:
            self.cb_config.addItem(
                "（暂无已保存配置，请到「备份表配置」创建）", None
            )
        self.cb_config.blockSignals(False)
        self._on_config_selection_changed()

    def _on_config_selection_changed(self) -> None:
        config = self._current_backup_config()
        self.btn_run_config_backup.setEnabled(config is not None)
        self._table_list_config = set()
        ds, schema = self._current_bak_context()
        if config is not None and ds and ds.id is not None and schema:
            items = self.store.get_backup_config_items(config.id)
            self._table_list_config = {
                item.table_name.upper()
                for item in items
                if item.datasource_id == ds.id
                and item.schema_name.upper() == schema.upper()
            }
        if (
            ds
            and ds.id is not None
            and self._table_list_context == (ds.id, schema)
        ):
            self._apply_table_filter()

    def _goto_manage_config(self) -> None:
        self.sub_tabs.setCurrentIndex(TAB_TABLE_CONFIG)

    def _on_bak_ds_changed(self) -> None:
        self._clear_table_list()
        ds = self._get_ds_by_id(self.cb_bak_ds.currentData())
        if self.isVisible():
            self._load_schemas_into(ds, self.cb_bak_schema)
        self._on_config_selection_changed()

    def showEvent(self, event) -> None:  # noqa: N802 - Qt 接口
        super().showEvent(event)
        if getattr(self, "_schemas_initialized", False):
            return
        self._schemas_initialized = True
        self._on_bak_ds_changed()
        self._on_full_ds_changed()

    def _on_bak_schema_changed(self) -> None:
        self._clear_table_list()
        self._on_config_selection_changed()

    def _on_refresh_tables(self) -> None:
        ds = self._get_ds_by_id(self.cb_bak_ds.currentData())
        schema = self.cb_bak_schema.currentText().strip()
        if not ds or not schema:
            QMessageBox.warning(self, "提示", "请先选择数据源和 Schema。")
            return
        self.btn_refresh_tables.setEnabled(False)
        self.log_fn("INFO", f"正在加载 {ds.conn_name}.{schema} 表列表...")

        def _fetch() -> List[Tuple[str, str]]:
            with DBClient(ds) as client:
                return client.list_tables(schema)

        self._worker = WorkerThread(_fetch)
        self._worker.finished_signal.connect(
            lambda tables, ds_id=ds.id, sch=schema: self._on_tables_loaded(
                tables, ds_id, sch
            )
        )
        self._worker.error_signal.connect(self._on_tables_error)
        self._worker.start()

    def _on_tables_loaded(
        self,
        tables: List[Tuple[str, str]],
        ds_id: Optional[int] = None,
        schema: str = "",
    ) -> None:
        self.btn_refresh_tables.setEnabled(True)
        current_ds, current_schema = self._current_bak_context()
        current_id = current_ds.id if current_ds else None
        if (current_id, current_schema) != (ds_id, schema):
            self.log_fn(
                "WARNING",
                "表列表加载完成时数据源/Schema 已变化，结果已丢弃，请重新刷新。",
            )
            return
        self._all_tables = tables
        self._table_list_context = (ds_id, schema) if ds_id is not None else None
        config = self._current_backup_config()
        self._table_list_config = set()
        if config is not None and ds_id is not None:
            items = self.store.get_backup_config_items(config.id)
            self._table_list_config = {
                item.table_name.upper()
                for item in items
                if item.datasource_id == ds_id
                and item.schema_name.upper() == schema.upper()
            }
        self._apply_table_filter()
        config_note = (
            f"；当前配置「{config.config_name}」在本库勾选 "
            f"{len(self._table_list_config)} 张"
            if config is not None
            else "；未选择备份配置"
        )
        self.log_fn(
            "INFO",
            f"加载完成，共 {len(tables)} 张表{config_note}。",
        )

    def _on_tables_error(self, err_info: tuple) -> None:
        self.btn_refresh_tables.setEnabled(True)
        self.log_fn("ERROR", f"加载表列表失败：{err_info[0]}")
        QMessageBox.critical(self, "错误", str(err_info[0]))

    def _apply_table_filter(self) -> None:
        kw = self.ed_table_filter.text().strip().upper()
        first_checked: Optional[QTableWidgetItem] = None
        self.tbl_backup_src.blockSignals(True)
        self.tbl_backup_src.setRowCount(0)
        for name, comment in self._all_tables:
            if kw and kw not in name.upper():
                continue
            r = self.tbl_backup_src.rowCount()
            self.tbl_backup_src.insertRow(r)
            checked = name.upper() in self._table_list_config
            chk = QTableWidgetItem()
            chk.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
            chk.setCheckState(
                Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
            )
            self.tbl_backup_src.setItem(r, 0, chk)
            self.tbl_backup_src.setItem(r, 1, QTableWidgetItem(name))
            self.tbl_backup_src.setItem(r, 2, QTableWidgetItem(comment or ""))
            if checked and first_checked is None:
                first_checked = chk
        self.tbl_backup_src.blockSignals(False)
        if first_checked is not None:
            QTimer.singleShot(
                0,
                lambda item=first_checked: self.tbl_backup_src.scrollToItem(item),
            )
        self._update_selected_count()

    def _toggle_all_tables(self, checked: bool) -> None:
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        self.tbl_backup_src.blockSignals(True)
        for r in range(self.tbl_backup_src.rowCount()):
            self.tbl_backup_src.item(r, 0).setCheckState(state)
        self.tbl_backup_src.blockSignals(False)
        self._update_selected_count()

    def _update_selected_count(self) -> None:
        cnt = sum(
            1
            for r in range(self.tbl_backup_src.rowCount())
            if self.tbl_backup_src.item(r, 0).checkState() == Qt.CheckState.Checked
        )
        self.lbl_selected_count.setText(f"已选表：{cnt} 张")

    # ------------------------------------------------------------------
    # 子 Tab 2：跨库备份表配置
    # ------------------------------------------------------------------
    def _refresh_cfg_config_list(
        self, select_id: Optional[int] = None
    ) -> None:
        target_id = (
            select_id if select_id is not None else self._cfg_current_id
        )
        self._cfg_configs = self.store.list_backup_configs()
        self.tbl_cfg_list.blockSignals(True)
        self.tbl_cfg_list.setRowCount(0)
        for config in self._cfg_configs:
            row = self.tbl_cfg_list.rowCount()
            self.tbl_cfg_list.insertRow(row)
            name_item = QTableWidgetItem(config.config_name)
            name_item.setData(Qt.ItemDataRole.UserRole, config.id)
            name_item.setToolTip(config.remark or config.config_name)
            self.tbl_cfg_list.setItem(row, 0, name_item)
            summary = QTableWidgetItem(
                f"{config.table_count} 表 / {config.datasource_count} 库"
            )
            summary.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.tbl_cfg_list.setItem(row, 1, summary)
            self.tbl_cfg_list.setItem(
                row, 2, QTableWidgetItem(config.updated_at)
            )
        target_row = -1
        if target_id is not None:
            for row, config in enumerate(self._cfg_configs):
                if config.id == target_id:
                    target_row = row
                    break
        self.tbl_cfg_list.blockSignals(False)
        if self._cfg_configs:
            self.lbl_cfg_list_status.setText(
                f"共 {len(self._cfg_configs)} 份配置"
            )
        else:
            self.lbl_cfg_list_status.setText(
                "还没有配置，可在右侧新建并添加表。"
            )
        if target_row >= 0:
            self.tbl_cfg_list.selectRow(target_row)
        else:
            self._cfg_current_id = None
            self._update_cfg_button_states()

    def _on_cfg_list_selected(self) -> None:
        row = self.tbl_cfg_list.currentRow()
        if row < 0 or row >= len(self._cfg_configs):
            return
        config = self._cfg_configs[row]
        self._cfg_current_id = config.id
        self.ed_cfg_name.setText(config.config_name)
        self.ed_cfg_remark.setText(config.remark)
        self._cfg_items = {}
        for item in self.store.get_backup_config_items(config.id):
            key = (
                item.datasource_id,
                item.schema_name.upper(),
                item.table_name.upper(),
            )
            self._cfg_items[key] = item
        self._refresh_cfg_items_table()
        self._update_cfg_button_states()

    def _reset_cfg_editor(
        self,
        clear_selection: bool = False,
        default_name: bool = False,
    ) -> None:
        self._cfg_current_id = None
        if clear_selection:
            self.tbl_cfg_list.blockSignals(True)
            self.tbl_cfg_list.clearSelection()
            self.tbl_cfg_list.setCurrentItem(None)
            self.tbl_cfg_list.blockSignals(False)
        self.ed_cfg_name.setText(
            f"配置_{datetime.now().strftime('%Y%m%d_%H%M')}"
            if default_name
            else ""
        )
        self.ed_cfg_remark.clear()
        self._cfg_items = {}
        self._refresh_cfg_items_table()
        self._update_cfg_button_states()

    def _on_cfg_new(self) -> None:
        self._reset_cfg_editor(clear_selection=True, default_name=True)
        self.ed_cfg_name.setFocus()
        self.ed_cfg_name.selectAll()

    def _ds_display_name(self, datasource_id: int) -> str:
        ds = self._get_ds_by_id(datasource_id)
        if ds is not None:
            return ds.conn_name
        for item in self._cfg_items.values():
            if item.datasource_id == datasource_id and item.datasource_name:
                return item.datasource_name
        return f"[已删除数据源 #{datasource_id}]"

    def _refresh_cfg_items_table(self) -> None:
        self.tbl_cfg_items.blockSignals(True)
        self.tbl_cfg_items.setRowCount(0)
        items = sorted(
            self._cfg_items.values(),
            key=lambda item: (
                self._ds_display_name(item.datasource_id),
                item.schema_name.upper(),
                item.table_name.upper(),
            ),
        )
        for item in items:
            row = self.tbl_cfg_items.rowCount()
            self.tbl_cfg_items.insertRow(row)
            name_item = QTableWidgetItem(
                self._ds_display_name(item.datasource_id)
            )
            name_item.setToolTip(self._ds_display_name(item.datasource_id))
            key = (
                item.datasource_id,
                item.schema_name.upper(),
                item.table_name.upper(),
            )
            name_item.setData(Qt.ItemDataRole.UserRole, key)
            self.tbl_cfg_items.setItem(row, 0, name_item)
            schema_item = QTableWidgetItem(item.schema_name)
            schema_item.setToolTip(item.schema_name)
            self.tbl_cfg_items.setItem(row, 1, schema_item)
            table_item = QTableWidgetItem(item.table_name)
            table_item.setToolTip(item.table_name)
            self.tbl_cfg_items.setItem(row, 2, table_item)
        self.tbl_cfg_items.blockSignals(False)
        self._update_cfg_counts()

    def _on_cfg_add_tables(self) -> None:
        dialog = AddConfigTablesDialog(
            self._datasources,
            set(self._cfg_items.keys()),
            self,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        for item in dialog.selected_items():
            key = (
                item.datasource_id,
                item.schema_name.upper(),
                item.table_name.upper(),
            )
            self._cfg_items[key] = item
        self._refresh_cfg_items_table()
        self._update_cfg_button_states()

    def _on_cfg_remove_items(self) -> None:
        rows = sorted(
            {index.row() for index in self.tbl_cfg_items.selectedIndexes()}
        )
        if not rows:
            QMessageBox.information(
                self, "提示", "请先在表清单中选择要移除的表。"
            )
            return
        for row in rows:
            cell = self.tbl_cfg_items.item(row, 0)
            if cell is None:
                continue
            key = cell.data(Qt.ItemDataRole.UserRole)
            if key is not None:
                self._cfg_items.pop(tuple(key), None)
        self._refresh_cfg_items_table()
        self._update_cfg_button_states()

    def _on_cfg_clear_items(self) -> None:
        if not self._cfg_items:
            return
        reply = QMessageBox.question(
            self,
            "确认清空",
            "确定清空当前配置中的全部表吗？\n（保存后生效）",
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        self._cfg_items = {}
        self._refresh_cfg_items_table()
        self._update_cfg_button_states()

    def _update_cfg_counts(self) -> None:
        table_count = len(self._cfg_items)
        ds_count = len({key[0] for key in self._cfg_items})
        self.lbl_cfg_counts.setText(
            f"{table_count} 张表 / {ds_count} 个库"
        )

    def _update_cfg_button_states(self) -> None:
        has_selection = self._cfg_current_id is not None
        has_items = bool(self._cfg_items)
        self.btn_cfg_update.setEnabled(has_selection)
        self.btn_cfg_delete.setEnabled(has_selection)
        self.btn_cfg_remove.setEnabled(has_items)
        self.btn_cfg_clear_items.setEnabled(has_items)

    def _on_cfg_save_new(self) -> None:
        try:
            config_id = self.store.create_backup_config(
                self.ed_cfg_name.text(),
                self.ed_cfg_remark.text(),
                list(self._cfg_items.values()),
            )
        except ValueError as exc:
            QMessageBox.warning(self, "保存失败", str(exc))
            return
        config_name = self.ed_cfg_name.text().strip()
        self.log_fn(
            "INFO",
            f"已保存跨库备份配置「{config_name}」"
            f"（{len(self._cfg_items)} 张表 / "
            f"{len({k[0] for k in self._cfg_items})} 个库）。",
        )
        self._cfg_current_id = config_id
        self._refresh_cfg_config_list(select_id=config_id)
        self._refresh_backup_config_combo(select_id=config_id)
        QMessageBox.information(
            self,
            "保存成功",
            f"配置「{config_name}」已保存，可在一键备份时选择使用。",
        )

    def _on_cfg_update(self) -> None:
        if self._cfg_current_id is None:
            QMessageBox.information(
                self, "提示", "请先在左侧列表中选择要更新的配置。"
            )
            return
        try:
            self.store.update_backup_config(
                self._cfg_current_id,
                self.ed_cfg_name.text(),
                self.ed_cfg_remark.text(),
                list(self._cfg_items.values()),
            )
        except ValueError as exc:
            QMessageBox.warning(self, "更新失败", str(exc))
            return
        config_name = self.ed_cfg_name.text().strip()
        self.log_fn(
            "INFO",
            f"已更新跨库备份配置「{config_name}」"
            f"（{len(self._cfg_items)} 张表）。",
        )
        self._refresh_cfg_config_list(select_id=self._cfg_current_id)
        self._refresh_backup_config_combo(select_id=self._cfg_current_id)
        QMessageBox.information(self, "更新成功", "当前配置已更新。")

    def _on_cfg_delete(self) -> None:
        if self._cfg_current_id is None:
            QMessageBox.information(
                self, "提示", "请先在左侧列表中选择要删除的配置。"
            )
            return
        config = next(
            (
                c
                for c in self._cfg_configs
                if c.id == self._cfg_current_id
            ),
            None,
        )
        name = config.config_name if config else "当前配置"
        reply = QMessageBox.question(
            self,
            "确认删除",
            f"确定删除配置「{name}」吗？\n"
            "（只删除配置，不会删除已备份的数据）",
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        self.store.delete_backup_config(self._cfg_current_id)
        self.log_fn("INFO", f"已删除备份表配置「{name}」。")
        self._cfg_current_id = None
        self._refresh_cfg_config_list()
        self._reset_cfg_editor(clear_selection=True)
        self._refresh_backup_config_combo()

    def _set_backup_buttons_enabled(self, enabled: bool) -> None:
        self.btn_run_backup.setEnabled(enabled)
        self.btn_run_config_backup.setEnabled(enabled)

    def _on_run_table_backup(self) -> None:
        ds = self._get_ds_by_id(self.cb_bak_ds.currentData())
        schema = self.cb_bak_schema.currentText().strip()
        version_tag = self.ed_version.text().strip()
        remark = self.ed_remark.text().strip()
        if not ds or not schema or not version_tag:
            QMessageBox.warning(self, "提示", "请确保已选择数据源、Schema 并填写版本号。")
            return
        if self._table_list_context != (ds.id, schema):
            QMessageBox.warning(
                self,
                "提示",
                "当前表列表与所选数据源/Schema 不一致，请先点击“刷新表列表”。",
            )
            return
        tables = [
            self.tbl_backup_src.item(r, 1).text()
            for r in range(self.tbl_backup_src.rowCount())
            if self.tbl_backup_src.item(r, 0).checkState() == Qt.CheckState.Checked
        ]
        if not tables:
            QMessageBox.warning(self, "提示", "请至少勾选一张需要备份的表。")
            return

        self._set_backup_buttons_enabled(False)
        overwrite = self.rb_overwrite.isChecked()
        self._worker = WorkerThread(
            self.backup_mgr.create_snapshot_backup,
            ds,
            schema,
            tables,
            version_tag,
            remark,
            overwrite,
            pass_log_cb=True,
        )
        self._worker.log_signal.connect(self.log_fn)
        self._worker.finished_signal.connect(self._on_table_backup_done)
        self._worker.error_signal.connect(self._on_table_backup_err)
        self._worker.start()

    def _on_run_configured_backup(self) -> None:
        version_tag = self.ed_version.text().strip()
        remark = self.ed_remark.text().strip()
        config = self._current_backup_config()
        if config is None:
            QMessageBox.warning(
                self,
                "提示",
                "请先到「备份表配置（多版本）」Tab 保存配置，"
                "并在此选择要备份的配置。",
            )
            return
        if not version_tag:
            QMessageBox.warning(self, "提示", "请填写版本号。")
            return
        items = self.store.get_backup_config_items(config.id)
        if not items:
            QMessageBox.warning(
                self,
                "提示",
                f"配置「{config.config_name}」中没有表，请先到"
                "「备份表配置（多版本）」Tab 更新配置。",
            )
            return

        groups: Dict[Tuple[int, str], List[str]] = {}
        for item in items:
            key = (item.datasource_id, item.schema_name)
            groups.setdefault(key, []).append(item.table_name)

        self._set_backup_buttons_enabled(False)
        overwrite = self.rb_overwrite.isChecked()
        self._active_config_backup_label = (
            f"「{config.config_name}」（{len(groups)} 个库/Schema）"
        )
        self.log_fn(
            "INFO",
            f"按跨库配置「{config.config_name}」准备备份 {len(items)} 张表"
            f"（{len(groups)} 个库/Schema）...",
        )

        def _do_backup(log_cb=None) -> List[BackupVersionRecord]:
            records: List[BackupVersionRecord] = []
            for (ds_id, schema_name), table_names in groups.items():
                ds = self._get_ds_by_id(ds_id)
                if ds is None:
                    if log_cb:
                        log_cb(
                            f"  警告：数据源 #{ds_id} 已被删除，跳过 "
                            f"{schema_name} 下的 {len(table_names)} 张表。"
                        )
                    continue
                with DBClient(ds) as client:
                    available = {
                        name.upper(): name
                        for name, _ in client.list_tables(schema_name)
                    }
                missing = [
                    name
                    for name in table_names
                    if name.upper() not in available
                ]
                valid = [
                    available[name.upper()]
                    for name in table_names
                    if name.upper() in available
                ]
                if missing and log_cb:
                    log_cb(
                        f"  警告：{ds.conn_name}.{schema_name} 中不存在，"
                        f"已跳过：{', '.join(missing)}"
                    )
                if not valid:
                    if log_cb:
                        log_cb(
                            f"  警告：{ds.conn_name}.{schema_name} "
                            "没有可备份的表，跳过。"
                        )
                    continue
                if log_cb:
                    log_cb(
                        f"  开始备份 {ds.conn_name}.{schema_name} 的 "
                        f"{len(valid)} 张表 ..."
                    )
                records.extend(
                    self.backup_mgr.create_snapshot_backup(
                        ds,
                        schema_name,
                        valid,
                        version_tag,
                        remark,
                        overwrite,
                        log_cb=log_cb,
                    )
                )
            if not records:
                raise ValueError(
                    "配置中的表在所有库中都不存在或无法备份，"
                    "请检查数据源和表清单。"
                )
            return records

        self._worker = WorkerThread(_do_backup, pass_log_cb=True)
        self._worker.log_signal.connect(self.log_fn)
        self._worker.finished_signal.connect(self._on_config_backup_done)
        self._worker.error_signal.connect(self._on_config_backup_err)
        self._worker.start()

    def _on_table_backup_done(self, records: List[BackupVersionRecord]) -> None:
        self._set_backup_buttons_enabled(True)
        self._on_cmp_ds_changed()
        QMessageBox.information(
            self, "备份完成", f"成功创建 {len(records)} 张表的版本快照备份！"
        )

    def _on_table_backup_err(self, err_info: tuple) -> None:
        self._set_backup_buttons_enabled(True)
        self.log_fn("ERROR", f"表备份失败：{err_info[0]}")
        QMessageBox.critical(self, "备份失败", str(err_info[0]))

    def _on_config_backup_done(
        self, records: List[BackupVersionRecord]
    ) -> None:
        self._set_backup_buttons_enabled(True)
        self._on_cmp_ds_changed()
        label = self._active_config_backup_label or "所选配置"
        self._active_config_backup_label = ""
        QMessageBox.information(
            self,
            "配置备份完成",
            f"已按配置{label}成功创建 {len(records)} 张表的版本快照备份！",
        )

    def _on_config_backup_err(self, err_info: tuple) -> None:
        self._set_backup_buttons_enabled(True)
        self._active_config_backup_label = ""
        self.log_fn("ERROR", f"配置备份失败：{err_info[0]}")
        QMessageBox.critical(self, "配置备份失败", str(err_info[0]))

    # ==================================================================
    # 子 Tab 2 事件处理（整库独立备份）
    # ==================================================================
    def _on_full_ds_changed(self) -> None:
        ds = self._get_ds_by_id(self.cb_full_ds.currentData())
        if self.isVisible():
            self._load_schemas_into(ds, self.cb_full_schema)

    def _on_scan_full_tables(self) -> None:
        ds = self._get_ds_by_id(self.cb_full_ds.currentData())
        schema = self.cb_full_schema.currentText().strip()
        if not ds or not schema:
            QMessageBox.warning(self, "提示", "请先选择数据源和 Schema。")
            return
        self.btn_scan_full.setEnabled(False)
        self.log_fn("INFO", f"正在扫描 {ds.conn_name}.{schema} 全部表...")

        def _fetch() -> List[Tuple[str, str]]:
            with DBClient(ds) as client:
                return client.list_tables(schema)

        self._worker = WorkerThread(_fetch)
        self._worker.finished_signal.connect(self._on_full_tables_loaded)
        self._worker.error_signal.connect(self._on_full_tables_error)
        self._worker.start()

    def _on_full_tables_loaded(self, tables: List[Tuple[str, str]]) -> None:
        self.btn_scan_full.setEnabled(True)
        self._full_schema_tables = tables
        self.tbl_full_preview.setRowCount(0)
        for name, comment in tables:
            r = self.tbl_full_preview.rowCount()
            self.tbl_full_preview.insertRow(r)
            self.tbl_full_preview.setItem(r, 0, QTableWidgetItem(name))
            self.tbl_full_preview.setItem(r, 1, QTableWidgetItem(comment or ""))
        self.lbl_full_count.setText(f"待备份表清单（共扫描到 {len(tables)} 张表）：")
        self.log_fn("INFO", f"扫描完成，共 {len(tables)} 张表。")

    def _on_full_tables_error(self, err_info: tuple) -> None:
        self.btn_scan_full.setEnabled(True)
        self.log_fn("ERROR", f"扫描表清单失败：{err_info[0]}")
        QMessageBox.critical(self, "错误", str(err_info[0]))

    def _on_run_full_backup(self) -> None:
        ds = self._get_ds_by_id(self.cb_full_ds.currentData())
        schema = self.cb_full_schema.currentText().strip()
        version_tag = self.ed_full_version.text().strip()
        remark = self.ed_full_remark.text().strip()
        if not ds or not schema or not version_tag:
            QMessageBox.warning(self, "提示", "请先选择数据源、Schema 并填写备份版本号。")
            return

        self.btn_run_full_backup.setEnabled(False)
        overwrite = self.rb_full_overwrite.isChecked()
        self._worker = WorkerThread(
            self.backup_mgr.create_full_schema_backup_as_datasource,
            ds,
            schema,
            None,
            version_tag,
            remark,
            overwrite,
            pass_log_cb=True,
        )
        self._worker.log_signal.connect(self.log_fn)
        self._worker.finished_signal.connect(self._on_full_backup_done)
        self._worker.error_signal.connect(self._on_full_backup_err)
        self._worker.start()

    def _on_full_backup_done(
        self, result: Tuple[DataSourceConfig, List[BackupVersionRecord]]
    ) -> None:
        self.btn_run_full_backup.setEnabled(True)
        new_ds, records = result
        self.datasources_changed.emit()
        self.refresh_datasources()
        QMessageBox.information(
            self,
            "整库备份完成",
            f"已成功备份 {len(records)} 张表到独立库 {new_ds.default_schema}，\n"
            f"并自动添加到数据源：{new_ds.conn_name}\n\n"
            "现在可以直接前往「3. 跨库结构与数据对比」选择该备份库进行对比！",
        )

    def _on_full_backup_err(self, err_info: tuple) -> None:
        self.btn_run_full_backup.setEnabled(True)
        self.log_fn("ERROR", f"整库备份失败：{err_info[0]}")
        QMessageBox.critical(self, "整库备份失败", str(err_info[0]))

    def _on_delete_backup_ds(self) -> None:
        row = self.tbl_backup_ds_list.currentRow()
        if row < 0:
            QMessageBox.information(self, "提示", "请先在列表中选择一条备份数据源。")
            return
        item = self.tbl_backup_ds_list.item(row, 0)
        ds_id = item.data(Qt.ItemDataRole.UserRole)
        reply = QMessageBox.question(
            self,
            "确认移除",
            f"确定从本地数据源列表中移除「{item.text()}」吗？（不会删除库内备份数据）",
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        self.store.delete_datasource(ds_id)
        self.datasources_changed.emit()
        self.refresh_datasources()

    def _on_drop_backup_schema(self) -> None:
        row = self.tbl_backup_ds_list.currentRow()
        if row < 0:
            QMessageBox.information(
                self, "提示", "请先在列表中选择要删除的备份数据源。"
            )
            return
        item = self.tbl_backup_ds_list.item(row, 0)
        ds_id = item.data(Qt.ItemDataRole.UserRole)
        ds = self._get_ds_by_id(ds_id)
        if ds is None:
            QMessageBox.warning(self, "提示", "数据源不存在，请刷新列表。")
            return
        if not (ds.conn_name or "").startswith("[备份] "):
            QMessageBox.warning(
                self,
                "提示",
                "只能删除由整库备份自动注册的 [备份] 数据源。\n"
                "普通数据源请到「数据源管理」中处理。",
            )
            return
        backup_schema = (
            ds.default_schema or ds.db_or_service or ""
        ).strip()
        if not backup_schema:
            QMessageBox.warning(
                self, "提示", "该备份数据源没有备份 Schema/库名。"
            )
            return

        text, ok = QInputDialog.getText(
            self,
            "确认删除备份库/Schema",
            f"此操作将永久删除备份库/Schema「{backup_schema}」及其所有表，\n"
            "同时清理相关版本记录和本地备份数据源配置，无法恢复。\n\n"
            f"请输入备份库名称「{backup_schema}」以确认：",
        )
        if not ok:
            return
        if text.strip().lower() != backup_schema.lower():
            QMessageBox.information(
                self, "已取消", "输入的备份库名称不匹配，未执行删除。"
            )
            return

        self.btn_drop_backup_schema.setEnabled(False)
        self.btn_del_backup_ds.setEnabled(False)
        self.log_fn("INFO", f"准备删除备份库/Schema：{backup_schema} ...")

        def _do_drop(log_cb=None) -> int:
            source_ids = self.store.list_backup_source_datasource_ids(
                backup_schema
            )
            source_ds = (
                self._get_ds_by_id(source_ids[0]) if source_ids else None
            )
            self.backup_mgr.delete_backup_schema(
                ds, source_ds, log_cb=log_cb
            )
            deleted_records = self.store.delete_backup_records_by_backup_schema(
                backup_schema
            )
            self.store.delete_datasource(ds.id)
            return deleted_records

        self._worker = WorkerThread(_do_drop, pass_log_cb=True)
        self._worker.log_signal.connect(self.log_fn)
        self._worker.finished_signal.connect(
            self._on_drop_backup_schema_done
        )
        self._worker.error_signal.connect(self._on_drop_backup_schema_err)
        self._worker.start()

    def _on_drop_backup_schema_done(self, deleted_records: int) -> None:
        self.btn_drop_backup_schema.setEnabled(True)
        self.btn_del_backup_ds.setEnabled(True)
        self.datasources_changed.emit()
        self.refresh_datasources()
        QMessageBox.information(
            self,
            "删除完成",
            f"备份库/Schema 已删除，清理本地版本记录 {deleted_records} 条。",
        )

    def _on_drop_backup_schema_err(self, err_info: tuple) -> None:
        self.btn_drop_backup_schema.setEnabled(True)
        self.btn_del_backup_ds.setEnabled(True)
        self.log_fn("ERROR", f"删除备份库/Schema 失败：{err_info[0]}")
        QMessageBox.critical(
            self,
            "删除失败",
            f"备份库/Schema 删除过程中出错：\n{err_info[0]}\n\n"
            "本地版本记录和数据源配置已保留，可重试。",
        )

    # ==================================================================
    # 子 Tab 1 下半区：基于历史版本对比导出增量 SQL
    # ==================================================================
    def _on_cmp_ds_changed(self) -> None:
        ds_id = self.cb_cmp_ds.currentData()
        self.cb_versions.blockSignals(True)
        self.cb_versions.clear()
        self._versions = self.store.list_backup_versions(ds_id) if ds_id else []
        for idx, v in enumerate(self._versions):
            self.cb_versions.addItem(
                f"{v.version_tag} ({v.created_at} - 包含 {v.table_count} 张表) [{v.schema_name}]",
                idx,
            )
        self.cb_versions.blockSignals(False)
        self._on_version_changed()

    def _on_version_changed(self) -> None:
        idx = self.cb_versions.currentData()
        self.tbl_diff_preview.setRowCount(0)
        self._diff_results.clear()
        self._version_records = []
        valid = idx is not None and 0 <= idx < len(self._versions)
        self.btn_del_version.setEnabled(bool(valid))
        if not valid:
            return
        v = self._versions[idx]
        self._version_records = self.store.list_backup_tables(
            v.datasource_id, v.schema_name, v.version_tag
        )
        for rec in self._version_records:
            r = self.tbl_diff_preview.rowCount()
            self.tbl_diff_preview.insertRow(r)
            chk = QTableWidgetItem()
            chk.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
            chk.setCheckState(Qt.CheckState.Checked)
            self.tbl_diff_preview.setItem(r, 0, chk)
            self.tbl_diff_preview.setItem(r, 1, QTableWidgetItem(rec.source_table))
            self.tbl_diff_preview.setItem(r, 2, QTableWidgetItem(rec.backup_table))
            for col, value in (
                (3, str(rec.row_count)),
                (4, "-"),
                (5, "-"),
                (6, "-"),
                (7, "-"),
                (8, "待对比"),
            ):
                item = QTableWidgetItem(value)
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if col == 8:
                    item.setForeground(QBrush(QColor(TEXT_MUTED)))
                self.tbl_diff_preview.setItem(r, col, item)

    def _on_delete_version_current(self) -> None:
        version = self._current_version_summary()
        if version is None:
            QMessageBox.warning(self, "提示", "请先选择一个历史版本。")
            return
        ds = self._get_ds_by_id(version.datasource_id)
        if not ds:
            QMessageBox.warning(self, "提示", "该版本对应的数据源已不存在。")
            return
        reply = QMessageBox.question(
            self,
            "确认删除版本快照",
            f"确定删除版本 {version.version_tag}（包含 "
            f"{version.table_count} 张库内备份表）吗？\n\n"
            "将 DROP 这些备份表，且不可恢复。",
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        records = self.store.list_backup_tables(
            version.datasource_id, version.schema_name, version.version_tag
        )
        self._pending_empty_backup_schemas = (
            self._backup_schemas_from_records(
                records, version.datasource_id
            )
        )
        self.btn_del_version.setEnabled(False)
        self._worker = WorkerThread(
            self.backup_mgr.delete_version_snapshot,
            ds,
            version.schema_name,
            version.version_tag,
            pass_log_cb=True,
        )
        self._worker.log_signal.connect(self.log_fn)
        self._worker.finished_signal.connect(self._on_delete_version_done)
        self._worker.error_signal.connect(self._on_delete_version_err)
        self._worker.start()

    def _on_delete_version_cross(self) -> None:
        version = self._current_version_summary()
        if version is None:
            QMessageBox.warning(self, "提示", "请先选择一个历史版本。")
            return
        tag = version.version_tag
        groups = self.store.list_backup_versions_by_tag(tag)
        if not groups:
            QMessageBox.information(
                self, "提示", "没有找到该版本号的备份记录。"
            )
            return
        lines: List[str] = []
        total = 0
        for group in groups:
            ds = self._get_ds_by_id(group.datasource_id)
            ds_name = (
                ds.conn_name
                if ds is not None
                else f"[已删除数据源 #{group.datasource_id}]"
            )
            lines.append(
                f"- {ds_name} / {group.schema_name}：{group.table_count} 张"
            )
            total += group.table_count
        preview = "\n".join(lines[:15])
        if len(lines) > 15:
            preview += f"\n...（其余 {len(lines) - 15} 个）"
        reply = QMessageBox.question(
            self,
            "确认跨库删除版本",
            f"版本号：{tag}\n\n"
            f"将在以下 {len(groups)} 个库/Schema 删除，共 {total} 张备份表：\n"
            f"{preview}\n\n"
            "此操作会 DROP 备份表，且不可恢复。确定继续吗？",
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        pending: Dict[str, int] = {}
        for group in groups:
            records = self.store.list_backup_tables(
                group.datasource_id, group.schema_name, tag
            )
            pending.update(
                self._backup_schemas_from_records(
                    records, group.datasource_id
                )
            )
        self._pending_empty_backup_schemas = pending
        self.btn_del_version.setEnabled(False)
        self._worker = WorkerThread(
            self._do_cross_delete_version, tag, pass_log_cb=True
        )
        self._worker.log_signal.connect(self.log_fn)
        self._worker.finished_signal.connect(
            self._on_delete_version_cross_done
        )
        self._worker.error_signal.connect(
            self._on_delete_version_cross_err
        )
        self._worker.start()

    def _do_cross_delete_version(
        self, version_tag: str, log_cb=None
    ) -> Tuple[int, int, int]:
        groups = self.store.list_backup_versions_by_tag(version_tag)
        dropped = 0
        total = 0
        group_count = 0
        for group in groups:
            group_count += 1
            total += group.table_count
            ds = self._get_ds_by_id(group.datasource_id)
            if ds is None:
                self.store.delete_backup_version(
                    group.datasource_id, group.schema_name, version_tag
                )
                if log_cb:
                    log_cb(
                        f"警告：数据源 #{group.datasource_id} 已删除，"
                        f"仅清理本地记录（{group.schema_name}）。"
                    )
                continue
            if log_cb:
                log_cb(
                    f"正在删除 {ds.conn_name}.{group.schema_name} 的版本 "
                    f"{version_tag} ..."
                )
            dropped_count, _record_count = self.backup_mgr.delete_version_snapshot(
                ds,
                group.schema_name,
                version_tag,
                log_cb=log_cb,
            )
            dropped += dropped_count
        return dropped, total, group_count

    def _on_delete_version_cross_done(
        self, result: Tuple[int, int, int]
    ) -> None:
        dropped, total, group_count = result
        self._on_cmp_ds_changed()
        self._offer_empty_backup_schema_cleanup(
            f"已跨 {group_count} 个库/Schema 删除版本，"
            f"清理 {dropped}/{total} 张备份表及本地记录。"
        )

    def _on_delete_version_cross_err(self, err_info: tuple) -> None:
        self.btn_del_version.setEnabled(True)
        self._pending_empty_backup_schemas = {}
        self.log_fn("ERROR", f"跨库删除版本失败：{err_info[0]}")
        QMessageBox.critical(self, "跨库删除失败", str(err_info[0]))

    def _on_delete_version_done(self, res: Tuple[int, int]) -> None:
        self._on_cmp_ds_changed()
        self._offer_empty_backup_schema_cleanup(
            f"已清理 {res[0]}/{res[1]} 张库内备份表及本地版本记录。"
        )

    def _on_delete_version_err(self, err_info: tuple) -> None:
        self.btn_del_version.setEnabled(True)
        self._pending_empty_backup_schemas = {}
        self.log_fn("ERROR", f"删除版本失败：{err_info[0]}")
        QMessageBox.critical(self, "删除失败", str(err_info[0]))

    # ------------------------------------------------------------------
    # 删除版本后的空备份库/Schema 清理
    # ------------------------------------------------------------------
    @staticmethod
    def _backup_schemas_from_records(
        records: List[BackupVersionRecord], source_ds_id: int
    ) -> Dict[str, int]:
        schemas: Dict[str, int] = {}
        for rec in records:
            backup_table = rec.backup_table or ""
            if "." in backup_table:
                schema = backup_table.split(".", 1)[0].strip()
                if schema:
                    schemas[schema] = source_ds_id
        return schemas

    def _find_empty_backup_schema_cleanups(
        self,
    ) -> List[
        Tuple[str, DataSourceConfig, Optional[DataSourceConfig]]
    ]:
        candidates = self._pending_empty_backup_schemas
        self._pending_empty_backup_schemas = {}
        if not candidates:
            return []
        backup_dss: Dict[str, DataSourceConfig] = {}
        for ds in self._datasources:
            if (
                (ds.conn_name or "").startswith("[备份] ")
                and ds.default_schema
            ):
                backup_dss[ds.default_schema.upper()] = ds
        cleanups = []
        for schema, source_ds_id in candidates.items():
            if self.store.list_backup_source_datasource_ids(schema):
                continue
            backup_ds = backup_dss.get(schema.upper())
            if backup_ds is None:
                continue
            cleanups.append(
                (
                    schema,
                    backup_ds,
                    self._get_ds_by_id(source_ds_id),
                )
            )
        return cleanups

    def _offer_empty_backup_schema_cleanup(self, message: str) -> None:
        cleanups = self._find_empty_backup_schema_cleanups()
        if not cleanups:
            QMessageBox.information(self, "删除完成", message)
            return
        names = "\n".join(f"- {schema}" for schema, _, _ in cleanups)
        reply = QMessageBox.question(
            self,
            "删除完成",
            f"{message}\n\n"
            "检测到以下整库备份的备份库/Schema 已没有版本记录：\n"
            f"{names}\n\n"
            "是否一并删除这些备份库/Schema？\n"
            "（删除前会确认库中无表，非空库会跳过；DROP 后不可恢复）",
        )
        if reply != QMessageBox.StandardButton.Yes:
            self.log_fn(
                "INFO",
                "已保留空备份库/Schema："
                + ", ".join(schema for schema, _, _ in cleanups),
            )
            return
        self._start_empty_backup_schema_cleanup(cleanups)

    def _start_empty_backup_schema_cleanup(
        self,
        cleanups: List[
            Tuple[str, DataSourceConfig, Optional[DataSourceConfig]]
        ],
    ) -> None:
        self.btn_del_version.setEnabled(False)

        def _do_cleanup(log_cb=None) -> int:
            removed = 0
            for schema, backup_ds, source_ds in cleanups:
                if self.store.list_backup_source_datasource_ids(schema):
                    if log_cb:
                        log_cb(f"跳过 {schema}：仍有版本记录。")
                    continue
                try:
                    with DBClient(backup_ds) as client:
                        if client.list_tables(schema):
                            if log_cb:
                                log_cb(f"跳过 {schema}：备份库中仍有表。")
                            continue
                except Exception as exc:
                    if log_cb:
                        log_cb(f"检查 {schema} 失败，跳过：{exc}")
                    continue
                try:
                    self.backup_mgr.delete_backup_schema(
                        backup_ds, source_ds, log_cb=log_cb
                    )
                    self.store.delete_backup_records_by_backup_schema(schema)
                    self.store.delete_datasource(backup_ds.id)
                    removed += 1
                except Exception as exc:
                    if log_cb:
                        log_cb(f"删除备份库/Schema {schema} 失败：{exc}")
            return removed

        self._worker = WorkerThread(_do_cleanup, pass_log_cb=True)
        self._worker.log_signal.connect(self.log_fn)
        self._worker.finished_signal.connect(
            self._on_empty_backup_schema_cleanup_done
        )
        self._worker.error_signal.connect(
            self._on_empty_backup_schema_cleanup_err
        )
        self._worker.start()

    def _on_empty_backup_schema_cleanup_done(self, removed: int) -> None:
        self.datasources_changed.emit()
        self.refresh_datasources()
        QMessageBox.information(
            self,
            "清理完成",
            f"已删除 {removed} 个空备份库/Schema 及其本地数据源配置。",
        )

    def _on_empty_backup_schema_cleanup_err(self, err_info: tuple) -> None:
        self.log_fn("ERROR", f"清理空备份库/Schema 失败：{err_info[0]}")
        self.refresh_datasources()
        QMessageBox.critical(
            self,
            "清理失败",
            f"清理空备份库/Schema 时出错：\n{err_info[0]}",
        )

    def _on_run_compare(self) -> None:
        idx = self.cb_versions.currentData()
        if idx is None or idx < 0 or idx >= len(self._versions):
            QMessageBox.warning(self, "提示", "请先选择一个历史版本。")
            return
        v = self._versions[idx]
        ds = self._get_ds_by_id(v.datasource_id)
        if not ds or not self._version_records:
            return

        self.btn_run_compare.setEnabled(False)
        records = list(self._version_records)
        pk_map = dict(self._custom_pk_map)

        def _do_compare(log_cb=None) -> Dict[str, DataDiffResult]:
            out: Dict[str, DataDiffResult] = {}
            with DBClient(ds) as client:
                for rec in records:
                    if "." in rec.backup_table:
                        b_schema, b_tbl = rec.backup_table.split(".", 1)
                    else:
                        b_schema, b_tbl = rec.schema_name, rec.backup_table
                    old_meta = client.get_table_meta(b_schema, b_tbl)
                    new_meta = client.get_table_meta(rec.schema_name, rec.source_table)
                    custom_pks = pk_map.get(rec.source_table.upper())
                    res = diff_table_data(
                        old_client=client,
                        old_schema=b_schema,
                        old_meta=old_meta,
                        new_client=client,
                        new_schema=rec.schema_name,
                        new_meta=new_meta,
                        target_table_name=rec.source_table,
                        custom_pks=custom_pks,
                        log_cb=log_cb,
                        include_schema=False,
                    )
                    out[rec.source_table] = res
            return out

        self._worker = WorkerThread(_do_compare, pass_log_cb=True)
        self._worker.log_signal.connect(self.log_fn)
        self._worker.finished_signal.connect(self._on_compare_done)
        self._worker.error_signal.connect(self._on_compare_err)
        self._worker.start()

    def _on_compare_done(self, results: Dict[str, DataDiffResult]) -> None:
        self.btn_run_compare.setEnabled(True)
        self._diff_results = results
        for r in range(self.tbl_diff_preview.rowCount()):
            tname = self.tbl_diff_preview.item(r, 1).text()
            res = results.get(tname)
            if not res:
                continue
            for col, value in (
                (3, res.old_row_count),
                (4, res.new_row_count),
                (5, res.insert_count),
                (6, res.update_count),
                (7, res.delete_count),
            ):
                item = QTableWidgetItem(str(value))
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.tbl_diff_preview.setItem(r, col, item)
            if res.warnings:
                status = f"有差异（{len(res.warnings)} 条警告）"
                for warning in res.warnings:
                    self.log_fn("WARNING", f"表 {tname}: {warning}")
            elif res.chunked_count:
                status = f"有差异（分块 {res.chunked_count} 行）"
            else:
                status = "有差异" if res.has_changes else "无变更"
            if res.chunked_count:
                self.log_fn(
                    "INFO",
                    f"表 {tname}: {res.chunked_count} 行大 BLOB 使用 "
                    "PL/SQL 分块导出。",
                )
            status_item = QTableWidgetItem(status)
            status_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            status_item.setForeground(
                QBrush(QColor(GOLD if res.has_changes or res.warnings else GREEN))
            )
            self.tbl_diff_preview.setItem(r, 8, status_item)

    def _on_compare_err(self, err_info: tuple) -> None:
        self.btn_run_compare.setEnabled(True)
        exc, _tb = err_info
        if isinstance(exc, MissingPrimaryKeyException):
            dlg = PrimaryKeySelectorDialog(exc.table_name, exc.columns, self)
            if dlg.exec() == QDialog.DialogCode.Accepted:
                self._custom_pk_map[exc.table_name.upper()] = dlg.selected_columns()
                self._on_run_compare()
                return
        self.log_fn("ERROR", f"增量对比失败：{exc}")
        QMessageBox.critical(self, "对比失败", str(exc))

    def _selected_export_tables(self) -> List[str]:
        names: List[str] = []
        for r in range(self.tbl_diff_preview.rowCount()):
            if self.tbl_diff_preview.item(r, 0).checkState() == Qt.CheckState.Checked:
                names.append(self.tbl_diff_preview.item(r, 1).text())
        return names

    def _current_version_summary(self) -> Optional[BackupVersionSummary]:
        idx = self.cb_versions.currentData()
        if idx is None or idx < 0 or idx >= len(self._versions):
            return None
        return self._versions[idx]

    def _export_context(self) -> Tuple[Optional[DataSourceConfig], str]:
        version = self._current_version_summary()
        if not version:
            return None, ""
        return self._get_ds_by_id(version.datasource_id), version.schema_name

    def _load_foreign_keys(self, ds: Optional[DataSourceConfig], schema: str):
        if not ds or not schema:
            return []
        try:
            with DBClient(ds) as client:
                return client.list_foreign_keys(schema)
        except Exception as exc:
            self.log_fn("WARNING", f"读取外键依赖失败，将按表名排序：{exc}")
            return []

    def _build_combined_sql(self, tables: List[str]) -> str:
        selected = [
            t
            for t in tables
            if (res := self._diff_results.get(t))
            and (res.has_changes or res.warnings)
        ]
        if not selected:
            return ""
        ds, schema = self._export_context()
        foreign_keys = (
            self._load_foreign_keys(ds, schema) if len(selected) > 1 else []
        )
        ordered = order_tables_by_foreign_keys(selected, foreign_keys)
        return build_fk_ordered_dml_script(
            self._diff_results,
            ordered,
            title=(
                "增量数据（已按外键依赖排序：INSERT/UPDATE 父表优先，"
                "DELETE 子表优先）"
            ),
            include_commit=False,
        )

    def _on_preview_sql(self) -> None:
        sql_text = self._build_combined_sql(self._selected_export_tables())
        if not sql_text.strip():
            QMessageBox.information(self, "提示", "当前没有可预览的增量 SQL（请先执行对比）。")
            return
        dlg = QDialog(self)
        dlg.setWindowTitle("增量 SQL 预览")
        dlg.resize(880, 580)
        lay = QVBoxLayout(dlg)
        lay.setContentsMargins(14, 14, 14, 14)
        lay.setSpacing(10)
        editor = QPlainTextEdit()
        editor.setObjectName("sqlPreviewDialog")
        editor.setReadOnly(True)
        editor.setPlainText(sql_text)
        SqlSyntaxHighlighter(editor.document())
        lay.addWidget(editor, 1)
        btn_row = QHBoxLayout()
        btn_row.addStretch()
        btn_close = QPushButton("关闭")
        mark_kind(btn_close, "ghost")
        btn_close.clicked.connect(dlg.accept)
        btn_row.addWidget(btn_close)
        lay.addLayout(btn_row)
        dlg.exec()

    def _on_export_single(self) -> None:
        selected = self._selected_export_tables()
        sql_text = self._build_combined_sql(selected)
        if not sql_text.strip():
            QMessageBox.information(self, "提示", "没有可导出的增量 SQL。")
            return
        changed = [
            t for t in selected
            if self._diff_results.get(t) and self._diff_results[t].has_changes
        ]
        if len(changed) == 1:
            res = self._diff_results[changed[0]]
            label = res.table_comment or res.table_name
        else:
            label = "增量同步脚本"
        default_name = build_sql_filename(
            self.ed_export_prefix.text(),
            self.ed_export_ver.text(),
            label,
        )
        path, _ = QFileDialog.getSaveFileName(
            self, "导出增量 SQL 文件", default_name, "SQL Files (*.sql)"
        )
        if not path:
            return
        Path(path).write_text(sql_text, encoding="utf-8")
        self.log_fn("INFO", f"已导出增量 SQL 至：{path}")
        QMessageBox.information(self, "导出成功", f"已保存至：\n{path}")

    def _on_export_multi(self) -> None:
        tables = [
            t for t in self._selected_export_tables()
            if self._diff_results.get(t) and self._diff_results[t].has_changes
        ]
        if not tables:
            QMessageBox.information(self, "提示", "没有有变更的表可导出。")
            return
        out_dir = QFileDialog.getExistingDirectory(self, "选择导出目录")
        if not out_dir:
            return
        out_path = Path(out_dir)
        prefix = self.ed_export_prefix.text()
        ver = self.ed_export_ver.text()
        export_time = datetime.now()

        def _next_filename(label: str, fallback: str) -> str:
            """同批文件共用导出时刻；重名时顺延 1 秒，仍保持时分秒格式。"""
            nonlocal export_time
            while True:
                fname = build_sql_filename(
                    prefix,
                    ver,
                    label,
                    fallback,
                    timestamp=export_time.strftime("%H%M%S"),
                )
                if not (out_path / fname).exists():
                    return fname
                export_time += timedelta(seconds=1)

        ds, schema = self._export_context()
        foreign_keys = (
            self._load_foreign_keys(ds, schema) if len(tables) > 1 else []
        )
        ordered = order_tables_by_foreign_keys(tables, foreign_keys)
        before, act_tables, after = split_act_export_groups(
            ordered, foreign_keys
        )

        file_count = 0
        exported_tables = 0

        def _write_table_file(table_name: str) -> None:
            nonlocal file_count, exported_tables
            res = self._diff_results[table_name]
            fname = _next_filename(res.table_comment, res.table_name)
            blocks = [f"-- 警告: {warning}" for warning in res.warnings]
            if res.chunked_count:
                blocks.append(
                    f"-- 提示: {res.chunked_count} 行大 BLOB 使用 PL/SQL "
                    "分块导出（DBMS_LOB.WRITEAPPEND）"
                )
                blocks.append(
                    "-- 说明: 若提示 DBMS_LOB 包不存在，请由 DBA 执行 "
                    "SP_CREATE_SYSTEM_PACKAGES(1,'DBMS_LOB');"
                )
                blocks.append(
                    "-- 说明: 本文件包含 PL/SQL 匿名块，请使用支持 END; / 的"
                    "工具执行，不要按分号硬切。"
                )
            blocks.extend(res.all_dml_sqls())
            (out_path / fname).write_text("\n".join(blocks), encoding="utf-8")
            file_count += 1
            exported_tables += 1

        for table_name in before:
            _write_table_file(table_name)

        if act_tables:
            content = build_fk_ordered_dml_script(
                self._diff_results,
                act_tables,
                title="ACT 相关表增量数据（已按外键依赖排序）",
                include_commit=False,
            )
            if content.strip():
                fname = _next_filename("ACT流程表增量", "ACT")
                (out_path / fname).write_text(content + "\n", encoding="utf-8")
                file_count += 1
                exported_tables += len(act_tables)

        for table_name in after:
            _write_table_file(table_name)

        merged_note = (
            f"，其中 {len(act_tables)} 张 ACT 表已合并为 1 个文件"
            if act_tables
            else ""
        )
        self.log_fn(
            "INFO",
            f"已导出 {file_count} 个 SQL 文件（覆盖 {exported_tables} 张表）"
            f"{merged_note}至：{out_dir}",
        )
        QMessageBox.information(
            self,
            "导出成功",
            f"已导出 {file_count} 个文件（覆盖 {exported_tables} 张表）"
            f"{merged_note}至：\n{out_dir}",
        )
