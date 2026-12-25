"""版本 Issue 汇总模块：项目/版本筛选、Markdown 报告与知识库表格。"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from PySide6.QtCore import QEvent, QPoint, QSignalBlocker, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QCursor, QDesktopServices, QKeyEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from niuma.modules.issue.config import SHARED_GITLAB_KEYS, IssueConfigStore
from niuma.modules.issue.services.clipboard import copy_html_table
from niuma.modules.issue.services.report import (
    build_confluence_table,
    filter_issue_projects,
    filter_project_paths,
    generate_single_version_report,
    milestone_fields,
)
from niuma.paths import app_data_dir
from niuma.services.gitlab_client import (
    GitLabClient,
    GitLabError,
    VersionReport,
    milestone_display_order,
)
from niuma.ui.theme import TEXT_MUTED, mark_kind
from niuma.ui.worker_threads import WorkerThread


LogFn = Callable[[str, str], None]


class _ProjectLineEdit(QLineEdit):
    """项目输入框：上下键导航弹层、回车加载、Esc 关闭、聚焦全选。"""

    navigate = Signal(int)
    enter_pressed = Signal()
    escape_pressed = Signal()

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802 - Qt 接口
        key = event.key()
        if key == Qt.Key.Key_Down:
            self.navigate.emit(1)
            return
        if key == Qt.Key.Key_Up:
            self.navigate.emit(-1)
            return
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.enter_pressed.emit()
            return
        if key == Qt.Key.Key_Escape:
            self.escape_pressed.emit()
            return
        if key == Qt.Key.Key_Tab:
            self.escape_pressed.emit()
        super().keyPressEvent(event)

    def focusInEvent(self, event) -> None:  # noqa: N802 - Qt 接口
        super().focusInEvent(event)
        QTimer.singleShot(0, self.selectAll)


class IssueModule(QWidget):
    """版本 Issue 汇总引擎。"""

    def __init__(
        self,
        log_fn: LogFn,
        parent: Optional[QWidget] = None,
        config_store: Optional[IssueConfigStore] = None,
    ) -> None:
        super().__init__(parent)
        self.log_fn = log_fn
        self._store = config_store or IssueConfigStore()
        self._config_data = dict(self._store.data)

        self._all_projects: List[str] = []
        self._project_matches: List[str] = []
        self._milestones: List[Dict[str, Any]] = []
        self._milestone_by_id: Dict[str, Dict[str, Any]] = {}
        self._selected_milestone: Optional[Dict[str, Any]] = None
        self._issue_urls: Dict[str, str] = {}
        self._last_report: Optional[Path] = None
        self._last_version: Optional[VersionReport] = None

        self._busy = False
        self._closing = False
        self._initialized = False
        self._first_shown = False
        self._workers: List[WorkerThread] = []

        self._build_ui()
        self._apply_config_to_ui()
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)

    # ------------------------------------------------------------------
    # 界面
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(10)

        outer.addWidget(self._build_connection_card())

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)
        splitter.addWidget(self._build_project_card())
        splitter.addWidget(self._build_issue_card())
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([430, 720])
        outer.addWidget(splitter, 1)

        self.lbl_status = QLabel("就绪")
        self.lbl_status.setObjectName("muted")
        outer.addWidget(self.lbl_status)

        self.popup = QListWidget(self)
        self.popup.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.popup.setUniformItemSizes(True)
        self.popup.hide()
        self.popup.itemClicked.connect(self._on_project_pick)

    def _card_title(self, text: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName("summaryLabel")
        return label

    def _muted_label(self, text: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName("muted")
        label.setWordWrap(True)
        return label

    def _build_connection_card(self) -> QWidget:
        card = QFrame()
        card.setObjectName("card")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)

        layout.addWidget(self._card_title("连接配置（同步至「公共配置」）"))
        grid = QGridLayout()
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(8)

        self.ed_url = QLineEdit()
        self.ed_url.setPlaceholderText("https://gitlab.example.com")
        self.ed_token = QLineEdit()
        self.ed_token.setEchoMode(QLineEdit.EchoMode.Password)
        self.ed_token.setPlaceholderText("GitLab Token")
        self.chk_show_token = QCheckBox("显示")
        self.chk_show_token.setMinimumWidth(64)
        self.btn_save = QPushButton("保存配置")
        self.btn_test = QPushButton("测试连接")

        grid.addWidget(QLabel("GitLab 地址"), 0, 0)
        grid.addWidget(self.ed_url, 0, 1)
        grid.addWidget(QLabel("Token"), 0, 2)
        grid.addWidget(self.ed_token, 0, 3)
        grid.addWidget(self.chk_show_token, 0, 4)
        grid.addWidget(self.btn_save, 0, 5)
        grid.addWidget(self.btn_test, 0, 6)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 1)
        layout.addLayout(grid)

        self.chk_show_token.toggled.connect(self._toggle_token_visibility)
        self.btn_save.clicked.connect(lambda: self._save_settings())
        self.btn_test.clicked.connect(self._test_connection)
        return card

    def _build_project_card(self) -> QWidget:
        card = QFrame()
        card.setObjectName("card")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(8)

        layout.addWidget(self._card_title("项目与版本"))
        layout.addWidget(
            self._muted_label(
                "项目（输入关键字模糊搜索，或直接输入 group/project）"
            )
        )

        self.ed_project = _ProjectLineEdit()
        self.ed_project.setPlaceholderText("group/project")
        layout.addWidget(self.ed_project)

        button_row = QHBoxLayout()
        button_row.setSpacing(8)
        self.btn_load_projects = QPushButton("加载我的项目")
        self.btn_load_versions = QPushButton("加载版本")
        mark_kind(self.btn_load_versions, "primary")
        button_row.addWidget(self.btn_load_projects)
        button_row.addWidget(self.btn_load_versions)
        layout.addLayout(button_row)

        layout.addWidget(self._muted_label("筛选版本（标题/日期）"))
        self.ed_filter = QLineEdit()
        self.ed_filter.setPlaceholderText("输入关键字筛选版本")
        layout.addWidget(self.ed_filter)

        self.tbl_versions = QTableWidget(0, 3)
        self.tbl_versions.setHorizontalHeaderLabels(["版本", "版本日期", "状态"])
        self._polish_table(self.tbl_versions)
        header = self.tbl_versions.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        self.tbl_versions.setColumnWidth(1, 115)
        self.tbl_versions.setColumnWidth(2, 72)
        layout.addWidget(self.tbl_versions, 1)

        self.ed_project.textEdited.connect(self._filter_projects)
        self.ed_project.navigate.connect(self._move_project)
        self.ed_project.enter_pressed.connect(self._on_project_enter)
        self.ed_project.escape_pressed.connect(self._hide_project_popup)
        self.ed_filter.textChanged.connect(lambda _t: self._apply_filter(False))
        self.btn_load_projects.clicked.connect(self._load_projects)
        self.btn_load_versions.clicked.connect(self._load_milestones)
        self.tbl_versions.itemSelectionChanged.connect(
            self._on_milestone_select
        )
        self.tbl_versions.cellDoubleClicked.connect(
            self._on_version_double_click
        )
        return card

    def _build_issue_card(self) -> QWidget:
        card = QFrame()
        card.setObjectName("card")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)

        layout.addWidget(self._card_title("版本 Issue"))
        self.lbl_version_info = QLabel("未选择版本")
        self.lbl_version_info.setWordWrap(True)
        self.lbl_version_info.setStyleSheet("font-weight: 600;")
        layout.addWidget(self.lbl_version_info)

        toolbar = QHBoxLayout()
        toolbar.setSpacing(8)
        self.btn_generate = QPushButton("生成 Markdown 报告")
        self.btn_generate.setMinimumHeight(36)
        self.btn_generate.setMinimumWidth(175)
        mark_kind(self.btn_generate, "primary")
        self.btn_copy = QPushButton("复制为知识库表格")
        self.btn_open_report = QPushButton("打开报告")
        self.btn_open_dir = QPushButton("打开输出目录")
        self.btn_open_gitlab = QPushButton("打开 GitLab")
        for button in (
            self.btn_generate,
            self.btn_copy,
            self.btn_open_report,
            self.btn_open_dir,
            self.btn_open_gitlab,
        ):
            toolbar.addWidget(button)
        toolbar.addStretch()
        layout.addLayout(toolbar)

        self.tbl_issues = QTableWidget(0, 5)
        self.tbl_issues.setHorizontalHeaderLabels(
            ["编号", "标题", "状态", "里程碑", "负责人"]
        )
        self._polish_table(self.tbl_issues)
        header = self.tbl_issues.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for col, width in ((0, 70), (2, 65), (3, 150), (4, 80)):
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.Fixed)
            self.tbl_issues.setColumnWidth(col, width)
        layout.addWidget(self.tbl_issues, 1)

        self.btn_generate.clicked.connect(self._generate_report)
        self.btn_copy.clicked.connect(self._copy_confluence_table)
        self.btn_open_report.clicked.connect(self._open_report)
        self.btn_open_dir.clicked.connect(self._open_output_dir)
        self.btn_open_gitlab.clicked.connect(self._open_milestone_url)
        self.tbl_issues.cellDoubleClicked.connect(self._open_issue_url)
        return card

    @staticmethod
    def _polish_table(table: QTableWidget) -> None:
        table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.verticalHeader().setVisible(False)
        table.verticalHeader().setDefaultSectionSize(28)
        table.setAlternatingRowColors(False)

    # ------------------------------------------------------------------
    # 配置
    # ------------------------------------------------------------------
    def _apply_config_to_ui(self) -> None:
        self.ed_url.setText(str(self._config_data.get("gitlab_url") or ""))
        self.ed_token.setText(str(self._config_data.get("token") or ""))
        self.ed_project.setText(str(self._config_data.get("project") or ""))
        self._update_controls()

    def _save_settings(self, silent: bool = False) -> None:
        values = {
            "gitlab_url": self.ed_url.text().strip(),
            "token": self.ed_token.text().strip(),
            "project": self.ed_project.text().strip(),
        }
        if not any(values.values()):
            return
        self._config_data = values
        self._store.data = values
        try:
            self._store.save()
        except OSError as exc:
            if not silent:
                QMessageBox.critical(self, "保存失败", str(exc))
            return
        self._log("INFO", f"配置已保存：{self._store.shared.path}")
        self._set_status(f"配置已保存：{self._store.shared.path}")

    def on_close(self) -> None:
        self._closing = True
        if not self._initialized:
            return
        self._save_settings(silent=True)

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt 接口
        self.on_close()
        super().closeEvent(event)

    def _refresh_connection_from_shared(self) -> None:
        """公共配置可能刚在「公共配置」页被修改，切回本页时同步连接字段。"""
        self._store.reload_shared()
        for key in SHARED_GITLAB_KEYS:
            self._config_data[key] = self._store.data.get(key, "")
        self._apply_config_to_ui()

    def showEvent(self, event) -> None:  # noqa: N802 - Qt 接口
        super().showEvent(event)
        if self._first_shown:
            self._refresh_connection_from_shared()
            return
        self._first_shown = True
        self._refresh_connection_from_shared()
        QTimer.singleShot(0, self._initialize_once)

    def _initialize_once(self) -> None:
        self._initialized = True
        loaded = False
        if self._store.exists():
            self._log("INFO", "已加载本地配置。")
            loaded = True
        else:
            legacy = self._store.find_legacy()
            if legacy is not None and self._store.import_legacy(legacy):
                try:
                    self._store.save()
                except OSError as exc:
                    QMessageBox.warning(self, "保存失败", str(exc))
                self._config_data = dict(self._store.data)
                self._apply_config_to_ui()
                self._log("INFO", "已加载本地配置。")
                loaded = True
        if not loaded:
            self._log(
                "INFO", "未找到配置文件，请填写 GitLab 地址和 Token。"
            )
        QTimer.singleShot(300, self._auto_start)

    def _auto_start(self) -> None:
        if self._closing:
            return
        if (
            self.ed_url.text().strip()
            and self.ed_token.text().strip()
            and self.ed_project.text().strip()
        ):
            self._load_milestones()

    def _toggle_token_visibility(self, checked: bool) -> None:
        self.ed_token.setEchoMode(
            QLineEdit.EchoMode.Normal
            if checked
            else QLineEdit.EchoMode.Password
        )

    # ------------------------------------------------------------------
    # 客户端与异步
    # ------------------------------------------------------------------
    def _client(self) -> GitLabClient:
        url = self.ed_url.text().strip()
        token = self.ed_token.text().strip()
        if not url:
            raise ValueError("请先填写 GitLab 地址")
        if not url.startswith(("http://", "https://")):
            raise ValueError("GitLab 地址需要以 http:// 或 https:// 开头")
        if not token:
            raise ValueError("请先填写 Token")
        return GitLabClient(url, token, timeout=30, verify=True)

    def _run_task(
        self,
        fn: Callable[[], Any],
        on_success: Callable[[Any], None],
        on_error: Optional[Callable[[Exception], None]] = None,
        busy_message: str = "处理中...",
    ) -> None:
        if self._busy:
            return
        self._set_busy(True, busy_message)
        worker = WorkerThread(fn)
        self._workers.append(worker)

        def _finish() -> None:
            if worker in self._workers:
                self._workers.remove(worker)
            self._set_busy(False)

        def _ok(result: Any) -> None:
            _finish()
            if not self._closing:
                on_success(result)

        def _err(err_info: Any) -> None:
            _finish()
            if self._closing:
                return
            exc = err_info[0] if isinstance(err_info, tuple) else err_info
            if on_error is not None:
                on_error(exc)
            else:
                self._handle_error(exc)

        worker.finished_signal.connect(_ok)
        worker.error_signal.connect(_err)
        worker.start()

    def _handle_error(self, exc: Exception) -> None:
        if isinstance(exc, GitLabError):
            message = str(exc)
        else:
            message = f"{type(exc).__name__}: {exc}"
        self._log("ERROR", f"ERROR: {message}")
        self._set_status("操作失败")
        QMessageBox.critical(self, "操作失败", message)

    def _set_busy(self, busy: bool, message: str = "") -> None:
        self._busy = busy
        if busy and message:
            self._set_status(message)
        self._update_controls()

    def _update_controls(self) -> None:
        busy = self._busy
        self.btn_test.setEnabled(not busy)
        self.btn_load_projects.setEnabled(not busy)
        self.btn_load_versions.setEnabled(not busy)
        self.btn_generate.setEnabled(
            not busy and self._selected_milestone is not None
        )
        self.btn_copy.setEnabled(not busy and self._last_version is not None)
        self.btn_open_report.setEnabled(
            self._last_report is not None and self._last_report.exists()
        )
        self.btn_open_dir.setEnabled(True)
        web_url = (
            str(self._selected_milestone.get("web_url") or "")
            if self._selected_milestone is not None
            else ""
        )
        self.btn_open_gitlab.setEnabled(bool(web_url))

    # ------------------------------------------------------------------
    # 日志 / 状态
    # ------------------------------------------------------------------
    def _log(self, level: str, message: str) -> None:
        try:
            self.log_fn(level, message)
        except Exception:
            pass

    def _set_status(self, text: str) -> None:
        self.lbl_status.setText(text)

    # ------------------------------------------------------------------
    # 项目弹层
    # ------------------------------------------------------------------
    def _filter_projects(self, text: str) -> None:
        if not self._all_projects:
            self._hide_project_popup()
            return
        self._project_matches = filter_project_paths(self._all_projects, text)
        self._fill_project_popup(self._project_matches)
        if self._project_matches:
            self._show_project_popup()
        else:
            self._hide_project_popup()

    def _fill_project_popup(self, paths: List[str]) -> None:
        self.popup.clear()
        for path in paths[:200]:
            self.popup.addItem(path)
        self.popup.setCurrentRow(-1)

    def _show_project_popup(self) -> None:
        if self.popup.count() == 0:
            self._hide_project_popup()
            return
        row_height = self.popup.sizeHintForRow(0) or 22
        height = max(1, min(self.popup.count(), 8)) * row_height + 4
        pos = self.ed_project.mapTo(
            self, QPoint(0, self.ed_project.height())
        )
        self.popup.setGeometry(
            pos.x(),
            pos.y(),
            max(self.ed_project.width(), 240),
            height,
        )
        self.popup.raise_()
        self.popup.show()

    def _hide_project_popup(self) -> None:
        self.popup.hide()

    def _move_project(self, delta: int) -> None:
        if not self.popup.isVisible():
            self._filter_projects(self.ed_project.text())
            self._show_project_popup()
        count = self.popup.count()
        if count == 0:
            return
        row = self.popup.currentRow()
        if row < 0:
            row = 0 if delta > 0 else count - 1
        else:
            row = max(0, min(count - 1, row + delta))
        self.popup.setCurrentRow(row)
        item = self.popup.currentItem()
        if item is not None:
            self.popup.scrollToItem(item)

    def _on_project_pick(self, item) -> None:
        if item is None:
            if self.popup.count() == 0:
                return
            item = self.popup.item(0)
        path = item.text()
        self._hide_project_popup()
        self.ed_project.setText(path)
        self._load_milestones()

    def _on_project_enter(self) -> None:
        if self.popup.isVisible() and self.popup.count() > 0:
            if self.popup.currentRow() < 0:
                self.popup.setCurrentRow(0)
            self._on_project_pick(self.popup.currentItem())
            return
        self._hide_project_popup()
        self._load_milestones()

    def eventFilter(self, obj, event) -> bool:  # noqa: N802 - Qt 接口
        if self.popup.isVisible() and event.type() == QEvent.Type.MouseButtonPress:
            pos = QCursor.pos()
            in_popup = self.popup.rect().contains(
                self.popup.mapFromGlobal(pos)
            )
            in_input = self.ed_project.rect().contains(
                self.ed_project.mapFromGlobal(pos)
            )
            if not (in_popup or in_input):
                self._hide_project_popup()
        return super().eventFilter(obj, event)

    # ------------------------------------------------------------------
    # 项目 / 版本加载
    # ------------------------------------------------------------------
    def _load_projects(self) -> None:
        if self._busy:
            return
        try:
            client = self._client()
        except ValueError as exc:
            QMessageBox.warning(self, "提示", str(exc))
            return
        self._run_task(
            lambda: client.find_projects(""),
            self._on_projects_loaded,
            busy_message="正在加载项目列表...",
        )

    def _on_projects_loaded(self, projects: List[Dict[str, Any]]) -> None:
        paths = filter_issue_projects(projects)
        self._all_projects = paths
        self._project_matches = list(paths)
        self._fill_project_popup(self._project_matches)
        self._log("INFO", f"已加载 {len(paths)} 个项目（仅路径以 /i 结尾）。")
        if not paths:
            self._hide_project_popup()
            self._set_status("没有找到路径以 /i 结尾的项目。")
            return
        self.ed_project.setFocus()
        self.ed_project.selectAll()
        self._show_project_popup()
        self._set_status(
            f"已加载 {len(paths)} 个项目；输入关键字可模糊筛选。"
        )

    def _load_milestones(self) -> None:
        if self._busy:
            return
        project = self.ed_project.text().strip()
        if not project:
            QMessageBox.warning(
                self, "提示", "请先选择或输入 GitLab 项目路径。"
            )
            return
        try:
            client = self._client()
        except ValueError as exc:
            QMessageBox.warning(self, "提示", str(exc))
            return
        self._run_task(
            lambda: client.get_milestones(project),
            lambda raw: self._on_milestones_loaded(project, raw),
            busy_message=f"正在加载 {project} 的版本...",
        )

    def _on_milestones_loaded(
        self, project: str, raw: List[Dict[str, Any]]
    ) -> None:
        self._milestones = milestone_display_order(raw)
        blocker = QSignalBlocker(self.ed_filter)
        self.ed_filter.clear()
        del blocker
        self._apply_filter(select_first=True)
        count = len(self._milestones)
        self._log("INFO", f"{project}：已加载 {count} 个版本。")
        if count:
            self._set_status(f"{project}：已加载 {count} 个版本，请选择版本。")
        else:
            self._set_status(f"{project} 没有里程碑。")

    def _apply_filter(self, select_first: bool) -> None:
        self.tbl_versions.blockSignals(True)
        self.tbl_versions.setRowCount(0)
        self._milestone_by_id.clear()
        self._selected_milestone = None
        self._last_report = None
        self._last_version = None
        self.lbl_version_info.setText("未选择版本")
        self._clear_issues()
        self.tbl_versions.blockSignals(False)

        query = self.ed_filter.text().strip().lower()
        self.tbl_versions.setRowCount(0)
        for index, milestone in enumerate(self._milestones):
            title = str(milestone.get("title") or "")
            date_text, state_text = milestone_fields(milestone)
            haystack = f"{title} {date_text} {state_text}".lower()
            if query and query not in haystack:
                continue
            row = self.tbl_versions.rowCount()
            self.tbl_versions.insertRow(row)
            first = QTableWidgetItem(title)
            first.setData(Qt.ItemDataRole.UserRole, milestone)
            self.tbl_versions.setItem(row, 0, first)
            self.tbl_versions.setItem(row, 1, QTableWidgetItem(date_text))
            self.tbl_versions.setItem(row, 2, QTableWidgetItem(state_text))
            milestone_id = str(milestone.get("id") or "") or f"m{index}"
            self._milestone_by_id[milestone_id] = milestone

        self._update_controls()
        if select_first and self.tbl_versions.rowCount() > 0:
            self.tbl_versions.setCurrentCell(0, 0)
            self._on_milestone_select()

    def _on_milestone_select(self) -> None:
        row = self.tbl_versions.currentRow()
        if row < 0:
            return
        item = self.tbl_versions.item(row, 0)
        if item is None:
            return
        milestone = item.data(Qt.ItemDataRole.UserRole)
        if not isinstance(milestone, dict):
            return
        self._selected_milestone = milestone
        title = str(milestone.get("title") or "")
        date_text, state_text = milestone_fields(milestone)
        self.lbl_version_info.setText(
            f"版本：{title}\n版本日期：{date_text}    状态：{state_text}"
        )
        self._last_report = None
        self._last_version = None
        self._clear_issues()
        self._set_status(f"已选择版本：{title}")
        self._update_controls()

    def _on_version_double_click(self, row: int, _column: int) -> None:
        self.tbl_versions.setCurrentCell(row, 0)
        self._generate_report()

    # ------------------------------------------------------------------
    # 报告生成
    # ------------------------------------------------------------------
    def _output_dir(self) -> Path:
        path = app_data_dir() / "issue_tracker" / "output"
        path.mkdir(parents=True, exist_ok=True)
        return path

    def _generate_report(self) -> None:
        if self._busy or self._selected_milestone is None:
            return
        project = self.ed_project.text().strip()
        milestone = dict(self._selected_milestone)
        milestone_id = int(milestone.get("id") or 0)
        if milestone_id <= 0:
            QMessageBox.critical(
                self, "错误", "该版本缺少里程碑 ID，无法读取 Issue。"
            )
            return
        try:
            client = self._client()
        except ValueError as exc:
            QMessageBox.warning(self, "提示", str(exc))
            return

        self._last_version = None
        self._update_controls()
        self._run_task(
            lambda: generate_single_version_report(
                project, milestone, self._output_dir(), client
            ),
            self._on_report_ready,
            busy_message="正在读取版本 Issue...",
        )

    def _on_report_ready(self, payload: tuple) -> None:
        version, path = payload
        self._last_report = Path(path)
        self._last_version = version
        count = len(version.issues)
        self.lbl_version_info.setText(
            f"版本：{version.name}\n"
            f"版本日期：{version.date_text}    状态：{version.state}    "
            f"Issue：{count}"
        )
        self._populate_issues(version)
        self._set_status(f"报告已生成：{path}")
        self._log(
            "INFO", f"版本 {version.name}：{count} 个 Issue，报告 {path}"
        )
        self._update_controls()
        if count == 0:
            QMessageBox.information(
                self, "提示", "该版本没有关联 Issue，已生成空报告。"
            )

    def _populate_issues(self, version: VersionReport) -> None:
        self.tbl_issues.setRowCount(0)
        self._issue_urls.clear()
        issues = sorted(version.issues.values(), key=lambda item: item.iid)
        for issue in issues:
            row = self.tbl_issues.rowCount()
            self.tbl_issues.insertRow(row)
            row_id = f"{issue.project_id}:{issue.iid}"
            number = QTableWidgetItem(f"#{issue.iid}")
            number.setData(Qt.ItemDataRole.UserRole, row_id)
            values = [
                number,
                QTableWidgetItem(issue.title),
                QTableWidgetItem(issue.state),
                QTableWidgetItem(issue.milestone),
                QTableWidgetItem(", ".join(issue.assignees)),
            ]
            for col, item in enumerate(values):
                if issue.state == "closed":
                    item.setForeground(QColor(TEXT_MUTED))
                self.tbl_issues.setItem(row, col, item)
            self._issue_urls[row_id] = issue.web_url

    def _clear_issues(self) -> None:
        self.tbl_issues.setRowCount(0)
        self._issue_urls.clear()

    # ------------------------------------------------------------------
    # Confluence / 打开
    # ------------------------------------------------------------------
    def _copy_confluence_table(self) -> None:
        if self._last_version is None:
            QMessageBox.warning(self, "提示", "请先生成当前版本的报告。")
            return
        html, plain = build_confluence_table(self._last_version)
        try:
            copy_html_table(html, plain)
        except Exception as exc:
            self._log("ERROR", f"复制知识库表格失败：{exc}")
            self._set_status("复制知识库表格失败")
            QMessageBox.critical(self, "复制失败", str(exc))
            return
        self._log("INFO", "已复制知识库表格到剪贴板。")
        self._set_status("已复制为知识库表格，可直接粘贴到知识库。")

    def _open_report(self) -> None:
        if self._last_report is not None and self._last_report.exists():
            QDesktopServices.openUrl(
                QUrl.fromLocalFile(str(self._last_report))
            )

    def _open_output_dir(self) -> None:
        try:
            path = self._output_dir()
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
        except Exception as exc:
            self._log("ERROR", f"打开输出目录失败：{exc}")

    def _open_milestone_url(self) -> None:
        if self._selected_milestone is None:
            return
        url = str(self._selected_milestone.get("web_url") or "")
        if url:
            QDesktopServices.openUrl(QUrl(url))

    def _open_issue_url(self, row: int, _column: int) -> None:
        item = self.tbl_issues.item(row, 0)
        if item is None:
            return
        row_id = str(item.data(Qt.ItemDataRole.UserRole) or "")
        url = self._issue_urls.get(row_id, "")
        if url:
            QDesktopServices.openUrl(QUrl(url))

    # ------------------------------------------------------------------
    # 连接测试
    # ------------------------------------------------------------------
    def _test_connection(self) -> None:
        if self._busy:
            return
        try:
            client = self._client()
        except ValueError as exc:
            QMessageBox.warning(self, "提示", str(exc))
            return

        def done(user: Dict[str, Any]) -> None:
            name = str(user.get("name") or "未知用户")
            username = str(user.get("username") or "—")
            self._log("INFO", f"连接成功：{username} {name}")
            self._set_status(f"连接成功：{username}")
            QMessageBox.information(
                self, "连接成功", f"当前用户：{name} ({username})"
            )

        self._run_task(
            client.get_current_user,
            done,
            busy_message="正在测试连接...",
        )
