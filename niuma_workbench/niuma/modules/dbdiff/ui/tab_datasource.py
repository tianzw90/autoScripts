"""页面 1：数据源配置管理（增删改查、一键连通性测试）。"""

from __future__ import annotations

from typing import Callable, List, Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QSplitter,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from niuma.modules.dbdiff.config.local_store import LocalStore
from niuma.modules.dbdiff.core.db_client import DBClient
from niuma.modules.dbdiff.core.models import DataSourceConfig
from niuma.ui.theme import mark_kind, polish_combo
from niuma.ui.worker_threads import WorkerThread


DEFAULT_PORTS = {
    "ORACLE": 1521,
    "DAMENG": 5236,
    "MYSQL": 3306,
}

DB_LABELS = {
    "ORACLE": "Oracle",
    "DAMENG": "达梦",
    "MYSQL": "MySQL",
}


class DataSourceTab(QWidget):
    """数据源管理页面。"""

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
        self._datasources: List[DataSourceConfig] = []
        self._current_id: Optional[int] = None
        self._worker: Optional[WorkerThread] = None

        self._init_ui()
        self.reload_list()

    def _init_ui(self) -> None:
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        splitter = QSplitter(Qt.Orientation.Horizontal)
        root.addWidget(splitter)

        # 左侧列表卡片
        left_panel = QWidget()
        left_panel.setObjectName("card")
        left_layout = QVBoxLayout(left_panel)
        left_layout.setContentsMargins(14, 14, 14, 14)
        left_layout.setSpacing(10)

        left_header = QHBoxLayout()
        title = QLabel("已配置数据源")
        title.setObjectName("sectionTitle")
        self.lbl_count = QLabel("0 个")
        self.lbl_count.setObjectName("muted")
        left_header.addWidget(title)
        left_header.addStretch()
        left_header.addWidget(self.lbl_count)
        left_layout.addLayout(left_header)

        self.list_widget = QListWidget()
        self.list_widget.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.list_widget.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.list_widget.currentRowChanged.connect(self._on_select_row)
        left_layout.addWidget(self.list_widget, 1)

        btn_new = QPushButton("＋ 新建连接")
        btn_new.clicked.connect(self._on_new)
        left_layout.addWidget(btn_new)
        splitter.addWidget(left_panel)

        # 右侧表单
        right_panel = QGroupBox("连接配置详情")
        form_wrap = QVBoxLayout(right_panel)
        form_wrap.setContentsMargins(16, 18, 16, 14)
        form_wrap.setSpacing(12)

        form = QFormLayout()
        form.setLabelAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        form.setHorizontalSpacing(14)
        form.setVerticalSpacing(10)

        self.ed_name = QLineEdit()
        self.ed_name.setPlaceholderText("例如：达梦生产库 / MySQL测试库")
        form.addRow("连接名称：", self.ed_name)

        self.cb_type = QComboBox()
        self.cb_type.addItem("Oracle (Thin 12.1+ / Thick 11g)", "ORACLE")
        self.cb_type.addItem("达梦 (DM8)", "DAMENG")
        self.cb_type.addItem("MySQL (5.7 / 8.0+)", "MYSQL")
        self.cb_type.currentIndexChanged.connect(self._on_type_changed)
        polish_combo(self.cb_type, 14)
        form.addRow("数据库类型：", self.cb_type)

        self.ed_host = QLineEdit()
        self.ed_host.setPlaceholderText("127.0.0.1")
        form.addRow("主机 IP：", self.ed_host)

        self.sp_port = QSpinBox()
        self.sp_port.setRange(1, 65535)
        self.sp_port.setValue(1521)
        form.addRow("端口：", self.sp_port)

        self.ed_db = QLineEdit()
        self.ed_db.setPlaceholderText("Oracle填ServiceName/SID，达梦/MySQL填库名")
        form.addRow("库名 / ServiceName：", self.ed_db)

        self.ed_user = QLineEdit()
        form.addRow("用户名：", self.ed_user)

        pwd_row = QHBoxLayout()
        pwd_row.setSpacing(6)
        self.ed_pwd = QLineEdit()
        self.ed_pwd.setEchoMode(QLineEdit.EchoMode.Password)
        self.btn_toggle_pwd = QToolButton()
        self.btn_toggle_pwd.setText("显示")
        self.btn_toggle_pwd.setToolTip("显示 / 隐藏密码")
        self.btn_toggle_pwd.setCheckable(True)
        self.btn_toggle_pwd.toggled.connect(self._on_toggle_pwd)
        pwd_row.addWidget(self.ed_pwd, 1)
        pwd_row.addWidget(self.btn_toggle_pwd)
        form.addRow("密码：", pwd_row)

        form_wrap.addLayout(form)

        btn_bar = QHBoxLayout()
        btn_bar.setSpacing(8)
        self.btn_test = QPushButton("测试连接")
        self.btn_save = QPushButton("保存配置")
        self.btn_delete = QPushButton("删除配置")
        mark_kind(self.btn_save, "primary")
        mark_kind(self.btn_delete, "danger")
        self.btn_test.clicked.connect(self._on_test_conn)
        self.btn_save.clicked.connect(self._on_save)
        self.btn_delete.clicked.connect(self._on_delete)
        btn_bar.addWidget(self.btn_test)
        btn_bar.addWidget(self.btn_save)
        btn_bar.addWidget(self.btn_delete)
        btn_bar.addStretch()
        form_wrap.addLayout(btn_bar)
        form_wrap.addStretch()

        hint = QLabel(
            "密码使用 Fernet 加密后保存在本地 ~/.db_diff_sync_tool/app_meta.db，"
            "不会上传到任何服务器。"
        )
        hint.setObjectName("muted")
        hint.setWordWrap(True)
        form_wrap.addWidget(hint)

        splitter.addWidget(right_panel)
        splitter.setSizes([340, 760])

    def reload_list(self) -> None:
        self._datasources = self.store.list_datasources()
        self.list_widget.clear()
        for ds in self._datasources:
            label = DB_LABELS.get(ds.db_type, ds.db_type)
            item = QListWidgetItem(f"[{label}] {ds.conn_name} ({ds.host}:{ds.port})")
            self.list_widget.addItem(item)
        self.lbl_count.setText(f"{len(self._datasources)} 个")
        if self._datasources and self.list_widget.currentRow() < 0:
            self.list_widget.setCurrentRow(0)

    def _on_select_row(self, row: int) -> None:
        if row < 0 or row >= len(self._datasources):
            return
        ds = self._datasources[row]
        self._current_id = ds.id
        self.ed_name.setText(ds.conn_name)
        idx = self.cb_type.findData(ds.db_type)
        if idx >= 0:
            self.cb_type.blockSignals(True)
            self.cb_type.setCurrentIndex(idx)
            self.cb_type.blockSignals(False)
        self.ed_host.setText(ds.host)
        self.sp_port.setValue(ds.port)
        self.ed_db.setText(ds.db_or_service)
        self.ed_user.setText(ds.username)
        self.ed_pwd.setText(ds.password)

    def _on_type_changed(self) -> None:
        db_type = self.cb_type.currentData()
        if db_type in DEFAULT_PORTS:
            self.sp_port.setValue(DEFAULT_PORTS[db_type])

    def _on_toggle_pwd(self, checked: bool) -> None:
        self.ed_pwd.setEchoMode(
            QLineEdit.EchoMode.Normal if checked else QLineEdit.EchoMode.Password
        )
        self.btn_toggle_pwd.setText("隐藏" if checked else "显示")

    def _on_new(self) -> None:
        self._current_id = None
        self.list_widget.clearSelection()
        self.ed_name.clear()
        self.ed_host.setText("127.0.0.1")
        self.sp_port.setValue(DEFAULT_PORTS.get(self.cb_type.currentData(), 1521))
        self.ed_db.clear()
        self.ed_user.clear()
        self.ed_pwd.clear()
        self.ed_name.setFocus()

    def _build_config_from_form(self) -> DataSourceConfig:
        name = self.ed_name.text().strip()
        host = self.ed_host.text().strip()
        db = self.ed_db.text().strip()
        user = self.ed_user.text().strip()
        if not name or not host or not user:
            raise ValueError("连接名称、主机 IP 和用户名不能为空")
        return DataSourceConfig(
            id=self._current_id,
            conn_name=name,
            db_type=self.cb_type.currentData(),
            host=host,
            port=int(self.sp_port.value()),
            db_or_service=db,
            username=user,
            password=self.ed_pwd.text(),
        )

    def _on_save(self) -> None:
        try:
            cfg = self._build_config_from_form()
            saved_id = self.store.save_datasource(cfg)
            self._current_id = saved_id
            self.reload_list()
            self.datasources_changed.emit()
            self.log_fn("INFO", f"已保存数据源配置：{cfg.conn_name} ({cfg.db_type})")
            QMessageBox.information(self, "成功", "数据源配置已加密保存。")
        except Exception as exc:
            QMessageBox.warning(self, "保存失败", str(exc))

    def _on_delete(self) -> None:
        if self._current_id is None:
            QMessageBox.information(self, "提示", "请先在左侧选择要删除的数据源。")
            return
        reply = QMessageBox.question(
            self, "确认删除", "确定要删除当前选中的数据源配置吗？"
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        self.store.delete_datasource(self._current_id)
        self._on_new()
        self.reload_list()
        self.datasources_changed.emit()
        self.log_fn("INFO", "已删除数据源配置。")

    def _on_test_conn(self) -> None:
        try:
            cfg = self._build_config_from_form()
        except Exception as exc:
            QMessageBox.warning(self, "参数错误", str(exc))
            return

        self.btn_test.setEnabled(False)
        self.log_fn("INFO", f"正在测试连接 {cfg.conn_name} ({cfg.host}:{cfg.port}) ...")

        def _do_test() -> str:
            with DBClient(cfg) as client:
                return client.test_connection()

        self._worker = WorkerThread(_do_test)
        self._worker.finished_signal.connect(self._on_test_ok)
        self._worker.error_signal.connect(self._on_test_err)
        self._worker.start()

    def _on_test_ok(self, version_info: str) -> None:
        self.btn_test.setEnabled(True)
        self.log_fn("INFO", f"连接测试成功：{version_info}")
        QMessageBox.information(self, "连接成功", f"数据库连通性测试通过！\n\n版本信息：\n{version_info}")

    def _on_test_err(self, err_info: tuple) -> None:
        self.btn_test.setEnabled(True)
        exc, _tb = err_info
        self.log_fn("ERROR", f"连接测试失败：{exc}")
        QMessageBox.critical(self, "连接失败", f"无法连接到数据库：\n{exc}")
