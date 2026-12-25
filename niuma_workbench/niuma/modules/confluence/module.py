"""知识库发布模块：空间/目录选择、GitLab 版本 Issue、可编辑模板发布页创建。"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import quote

from PySide6.QtCore import QSignalBlocker, Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSplitter,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from niuma.modules.confluence.config import (
    DEFAULT_TITLE_TEMPLATE,
    SHARED_CONFLUENCE_KEYS,
    SHARED_GITLAB_KEYS,
    ConfluenceConfigStore,
)
from niuma.modules.confluence.services.confluence_client import (
    ConfluenceClient,
    ConfluenceError,
)
from niuma.modules.confluence.services.issues import build_issue_rows
from niuma.modules.confluence.services.release_template import (
    DEFAULT_PAGE_TEMPLATE,
    DEFAULT_RELEASE_SERVICES_EMPTY,
    DEFAULT_TEMPLATE_NAME,
    SQL_FLOW_DEFAULT_BRANCH,
    SQL_FLOW_PROJECT,
    TEMPLATE_PLACEHOLDERS,
    render_release_template,
)
from niuma.modules.confluence.services.release_services import (
    ReleaseService,
    collect_release_services,
    resolve_version_window,
)
from niuma.modules.confluence.tree import PageNode, build_forest, index_pages
from niuma.modules.confluence.views.template_dialog import TemplateEditorDialog
from niuma.services.gitlab_client import (
    GitLabClient,
    GitLabError,
    milestone_display_order,
    natural_key,
)
from niuma.ui.theme import (
    BORDER,
    GOLD,
    RED,
    SURFACE_ALT,
    TEXT_MUTED,
    mark_kind,
    polish_combo,
)
from niuma.ui.worker_threads import WorkerThread


LogFn = Callable[[str, str], None]


def default_version() -> str:
    """当天版本号，月/日不补零（与旧客户端一致）。"""
    now = datetime.now()
    return f"{now.year}年{now.month}月{now.day}日版本"


class ConfluenceModule(QWidget):
    """知识库发布引擎（Confluence 后端）。"""

    def __init__(
        self,
        log_fn: LogFn,
        parent: Optional[QWidget] = None,
        config_store: Optional[ConfluenceConfigStore] = None,
    ) -> None:
        super().__init__(parent)
        self.log_fn = log_fn
        self._store = config_store or ConfluenceConfigStore()
        self._config_data: Dict[str, Any] = dict(self._store.data)
        self._title_template = str(
            self._config_data.get("page_title_template") or DEFAULT_TITLE_TEMPLATE
        )
        self._milestone_state = str(
            self._config_data.get("gitlab_milestone_state") or "all"
        )
        self._templates: Dict[str, str] = {}
        self._selected_template_name = ""

        self._space_map: Dict[str, str] = {}
        self._space_display_by_key: Dict[str, str] = {}
        self._pages: List[Dict[str, Any]] = []
        self._page_by_id: Dict[str, Dict[str, Any]] = {}
        self._page_children: Dict[str, List[Dict[str, Any]]] = {}
        self._roots: List[Dict[str, Any]] = []
        self._selected_parent: Optional[Dict[str, Any]] = None

        self._milestones: List[Dict[str, Any]] = []
        self._milestone_by_title: Dict[str, Dict[str, Any]] = {}
        self._selected_milestone: Optional[Dict[str, Any]] = None
        self._issue_rows: List[tuple] = []
        self._issue_state = "none"
        self._issue_seq = 0
        self._milestone_seq = 0
        self._last_page: Optional[Dict[str, Any]] = None
        self._last_url = ""

        self._busy = False
        self._closing = False
        self._first_shown = False
        self._initialized = False
        self._workers: List[WorkerThread] = []

        self._build_ui()
        self._apply_config_to_ui()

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
        splitter.addWidget(self._build_tree_card())
        splitter.addWidget(self._build_publish_card())
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([430, 720])
        outer.addWidget(splitter, 1)

        self.lbl_status = QLabel("就绪")
        self.lbl_status.setObjectName("muted")
        outer.addWidget(self.lbl_status)

    def _muted_label(self, text: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName("muted")
        return label

    def _card_title(self, text: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName("summaryLabel")
        return label

    def _build_connection_card(self) -> QWidget:
        card = QFrame()
        card.setObjectName("card")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)

        layout.addWidget(
            self._card_title("连接配置（知识库 / GitLab · 同步至「公共配置」）")
        )

        grid = QGridLayout()
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(8)

        self.ed_url = QLineEdit()
        self.ed_url.setPlaceholderText("https://confluence.example.com")
        self.ed_token = QLineEdit()
        self.ed_token.setEchoMode(QLineEdit.EchoMode.Password)
        self.ed_token.setPlaceholderText("知识库 Token")
        self.chk_show_token = QCheckBox("显示")
        self.chk_show_token.setMinimumWidth(64)
        self.btn_save = QPushButton("保存配置")
        self.btn_test = QPushButton("测试连接")

        grid.addWidget(QLabel("知识库地址"), 0, 0)
        grid.addWidget(self.ed_url, 0, 1)
        grid.addWidget(QLabel("Token"), 0, 2)
        grid.addWidget(self.ed_token, 0, 3)
        grid.addWidget(self.chk_show_token, 0, 4)
        grid.addWidget(self.btn_save, 0, 5)
        grid.addWidget(self.btn_test, 0, 6)

        self.ed_gitlab_url = QLineEdit()
        self.ed_gitlab_url.setPlaceholderText("https://gitlab.example.com")
        self.ed_gitlab_token = QLineEdit()
        self.ed_gitlab_token.setEchoMode(QLineEdit.EchoMode.Password)
        self.ed_gitlab_token.setPlaceholderText("GitLab Token")
        self.ed_gitlab_project = QLineEdit()
        self.ed_gitlab_project.setPlaceholderText("group/project")
        self.btn_test_gitlab = QPushButton("测试 GitLab")

        grid.addWidget(QLabel("GitLab 地址"), 1, 0)
        grid.addWidget(self.ed_gitlab_url, 1, 1)
        grid.addWidget(QLabel("Token"), 1, 2)
        grid.addWidget(self.ed_gitlab_token, 1, 3)
        grid.addWidget(QLabel("项目"), 1, 4)
        grid.addWidget(self.ed_gitlab_project, 1, 5)
        grid.addWidget(self.btn_test_gitlab, 1, 6)

        grid.setColumnStretch(1, 2)
        grid.setColumnStretch(3, 2)
        grid.setColumnStretch(5, 2)
        layout.addLayout(grid)

        self.chk_show_token.toggled.connect(self._toggle_token_visibility)
        self.btn_save.clicked.connect(lambda: self._save_settings(reload=True))
        self.btn_test.clicked.connect(self._test_connection)
        self.btn_test_gitlab.clicked.connect(self._test_gitlab)
        for widget in (self.ed_url, self.ed_token):
            widget.textChanged.connect(self._update_controls)

        return card

    def _build_tree_card(self) -> QWidget:
        card = QFrame()
        card.setObjectName("card")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(8)

        layout.addWidget(self._card_title("空间与目录"))
        layout.addWidget(self._muted_label("空间"))
        self.cb_space = QComboBox()
        self.cb_space.setEditable(False)
        polish_combo(self.cb_space, 16)
        layout.addWidget(self.cb_space)

        self.btn_refresh_spaces = QPushButton("刷新空间")
        layout.addWidget(self.btn_refresh_spaces)

        layout.addWidget(
            self._muted_label("目录（选择父页面，可输入关键字筛选）")
        )
        self.ed_filter = QLineEdit()
        self.ed_filter.setPlaceholderText("输入关键字筛选目录")
        layout.addWidget(self.ed_filter)

        self.tree_pages = QTreeWidget()
        self.tree_pages.setHeaderHidden(True)
        self.tree_pages.setColumnCount(1)
        self.tree_pages.setColumnWidth(0, 420)
        self.tree_pages.setSelectionMode(
            QTreeWidget.SelectionMode.SingleSelection
        )
        self.tree_pages.setUniformRowHeights(True)
        layout.addWidget(self.tree_pages, 1)

        self.cb_space.currentIndexChanged.connect(self._on_space_selected)
        self.btn_refresh_spaces.clicked.connect(self._load_spaces)
        self.ed_filter.textChanged.connect(self._apply_page_filter)
        self.tree_pages.itemSelectionChanged.connect(self._on_page_select)

        return card

    def _build_publish_card(self) -> QWidget:
        card = QFrame()
        card.setObjectName("card")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)

        layout.addWidget(self._card_title("发布内容"))

        self.lbl_selection = QLabel("空间：未选择    目录：未选择")
        self.lbl_selection.setWordWrap(True)
        self.lbl_selection.setStyleSheet("font-weight: 600;")
        layout.addWidget(self.lbl_selection)

        form = QGridLayout()
        form.setHorizontalSpacing(8)
        form.setVerticalSpacing(8)

        self.cb_version = QComboBox()
        self.cb_version.setEditable(True)
        self.cb_version.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.cb_version.setMaxVisibleItems(16)
        polish_combo(self.cb_version, 18)

        self.btn_refresh_versions = QPushButton("刷新版本")
        self.btn_load_issues = QPushButton("读取 Issue")
        self.lbl_issue_info = QLabel("未读取 Issue")
        self.lbl_issue_info.setMinimumWidth(150)

        form.addWidget(QLabel("版本"), 0, 0)
        form.addWidget(self.cb_version, 0, 1)
        form.addWidget(self.btn_refresh_versions, 0, 2)
        form.addWidget(self.btn_load_issues, 0, 3)
        form.addWidget(self.lbl_issue_info, 0, 4)

        self.ed_title = QLineEdit()
        form.addWidget(QLabel("页面标题"), 1, 0)
        form.addWidget(self.ed_title, 1, 1, 1, 4)

        self.cb_template = QComboBox()
        self.cb_template.setEditable(False)
        polish_combo(self.cb_template, 18)
        self.btn_edit_template = QPushButton("编辑模板")
        self.btn_new_template = QPushButton("新建模板")
        template_row = QHBoxLayout()
        template_row.setSpacing(8)
        template_row.addWidget(self.cb_template, 1)
        template_row.addWidget(self.btn_edit_template)
        template_row.addWidget(self.btn_new_template)
        form.addWidget(QLabel("模板"), 2, 0)
        form.addLayout(template_row, 2, 1, 1, 4)

        self.cb_sql_branch = QComboBox()
        self.cb_sql_branch.setEditable(True)
        self.cb_sql_branch.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.cb_sql_branch.setMaxVisibleItems(18)
        self.cb_sql_branch.setToolTip(f"SQL 流程仓库：{SQL_FLOW_PROJECT}")
        polish_combo(self.cb_sql_branch, 18)
        self.btn_refresh_sql_branch = QPushButton("刷新分支")
        self.btn_refresh_sql_branch.setToolTip(
            f"从 {SQL_FLOW_PROJECT} 读取分支列表"
        )
        form.addWidget(QLabel("SQL 流程分支"), 3, 0)
        form.addWidget(self.cb_sql_branch, 3, 1, 1, 2)
        form.addWidget(self.btn_refresh_sql_branch, 3, 3)

        form.setColumnStretch(1, 1)
        layout.addLayout(form)

        tip = QLabel(
            "模板可编辑 · 生成时选择模板 · Issue 表和 SQL 分支自动填充"
        )
        tip.setStyleSheet(f"color: {GOLD}; font-weight: 600;")
        tip.setWordWrap(True)
        layout.addWidget(tip)

        layout.addWidget(self._build_template_summary())

        button_row = QHBoxLayout()
        button_row.setSpacing(10)
        self.btn_create = QPushButton("创建知识库页面")
        self.btn_create.setMinimumWidth(180)
        mark_kind(self.btn_create, "primary")
        self.btn_open = QPushButton("打开页面")
        mark_kind(self.btn_open, "ghost")
        button_row.addWidget(self.btn_create)
        button_row.addWidget(self.btn_open)
        button_row.addStretch()
        layout.addLayout(button_row)
        layout.addStretch(1)

        self.btn_refresh_versions.clicked.connect(self._load_milestones)
        self.btn_load_issues.clicked.connect(self._load_issues)
        self.btn_create.clicked.connect(self._create_page)
        self.btn_open.clicked.connect(self._open_last_page)
        self.cb_version.activated.connect(self._on_version_activated)
        self.cb_version.currentTextChanged.connect(self._on_version_text_changed)
        self.cb_version.lineEdit().editingFinished.connect(self._on_version_typed)
        self.ed_title.textChanged.connect(self._update_controls)
        self.cb_template.currentIndexChanged.connect(self._on_template_changed)
        self.btn_edit_template.clicked.connect(self._edit_template)
        self.btn_new_template.clicked.connect(self._new_template)
        self.btn_refresh_sql_branch.clicked.connect(
            lambda: self._load_sql_branches(silent=False)
        )
        return card

    def _build_template_summary(self) -> QWidget:
        frame = QFrame()
        frame.setObjectName("templateSummary")
        frame.setStyleSheet(
            f"QFrame#templateSummary {{ background: {SURFACE_ALT}; "
            f"border: 1px solid {BORDER}; border-radius: 8px; }}"
        )
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(4)
        self.lbl_template_summary = QLabel("当前模板：未选择")
        self.lbl_template_summary.setStyleSheet(f"color: {GOLD}; font-weight: 600;")
        self.lbl_template_summary.setWordWrap(True)
        self.lbl_template_hint = QLabel("")
        self.lbl_template_hint.setStyleSheet(f"color: {TEXT_MUTED};")
        self.lbl_template_hint.setWordWrap(True)
        layout.addWidget(self.lbl_template_summary)
        layout.addWidget(self.lbl_template_hint)
        return frame

    # ------------------------------------------------------------------
    # 配置
    # ------------------------------------------------------------------
    def _apply_config_to_ui(self) -> None:
        data = self._config_data
        self.ed_url.setText(str(data.get("confluence_url") or ""))
        self.ed_token.setText(str(data.get("token") or ""))
        self.ed_gitlab_url.setText(str(data.get("gitlab_url") or ""))
        self.ed_gitlab_token.setText(str(data.get("gitlab_token") or ""))
        self.ed_gitlab_project.setText(str(data.get("gitlab_project") or ""))
        self._title_template = str(
            data.get("page_title_template") or DEFAULT_TITLE_TEMPLATE
        )
        self._milestone_state = str(data.get("gitlab_milestone_state") or "all")

        self._templates = self._normalize_templates(data.get("page_templates"))
        selected = str(data.get("selected_template") or "").strip()
        if selected not in self._templates:
            selected = next(iter(self._templates))
        self._selected_template_name = selected
        self._refresh_template_combo()

        branch = str(data.get("sql_flow_branch") or SQL_FLOW_DEFAULT_BRANCH)
        blocker = QSignalBlocker(self.cb_sql_branch)
        self.cb_sql_branch.clear()
        self.cb_sql_branch.setEditText(branch)
        del blocker

        version = default_version()
        blocker = QSignalBlocker(self.cb_version)
        self.cb_version.clear()
        self.cb_version.setEditText(version)
        del blocker
        self._update_title()
        self._update_controls()

    @staticmethod
    def _normalize_templates(raw: Any) -> Dict[str, str]:
        templates: Dict[str, str] = {}
        if isinstance(raw, dict):
            for name, content in raw.items():
                clean_name = str(name or "").strip()
                clean_content = str(content or "")
                if clean_name and clean_content.strip():
                    templates[clean_name] = clean_content
        if not templates:
            templates = {DEFAULT_TEMPLATE_NAME: DEFAULT_PAGE_TEMPLATE}
        return templates

    def _refresh_template_combo(self) -> None:
        blocker = QSignalBlocker(self.cb_template)
        self.cb_template.clear()
        for name in self._templates:
            self.cb_template.addItem(name, name)
        index = self.cb_template.findData(self._selected_template_name)
        if index < 0 and self.cb_template.count():
            index = 0
        self.cb_template.setCurrentIndex(max(index, 0))
        del blocker
        if self.cb_template.currentData():
            self._selected_template_name = str(self.cb_template.currentData())
        self._update_template_summary()

    def _current_template_name(self) -> str:
        data = self.cb_template.currentData()
        if data:
            return str(data)
        return self.cb_template.currentText().strip()

    def _current_template_content(self) -> str:
        return self._templates.get(self._current_template_name(), "")

    def _on_template_changed(self, _index: int) -> None:
        name = self._current_template_name()
        if name:
            self._selected_template_name = name
        self._update_template_summary()
        self._update_controls()

    def _update_template_summary(self) -> None:
        name = self._current_template_name() or "未选择"
        content = self._current_template_content()
        self.lbl_template_summary.setText(f"当前模板：{name}")
        if not content:
            self.lbl_template_hint.setText("模板内容为空，请先编辑模板。")
            self.lbl_template_hint.setStyleSheet(f"color: {RED};")
            return
        if "{{issue_table}}" in content:
            placeholders = [
                key for key in TEMPLATE_PLACEHOLDERS if key in content
            ]
            self.lbl_template_hint.setText(
                "生成时自动填充：" + "、".join(placeholders)
            )
            self.lbl_template_hint.setStyleSheet(f"color: {TEXT_MUTED};")
        else:
            self.lbl_template_hint.setText(
                "当前模板没有 {{issue_table}} 占位符，生成页面不会包含 Issue 表。"
            )
            self.lbl_template_hint.setStyleSheet(f"color: {GOLD};")

    def _unique_template_name(self, base: str) -> str:
        name = base
        index = 2
        while name in self._templates:
            name = f"{base} {index}"
            index += 1
        return name

    def _edit_template(self) -> None:
        name = self._current_template_name()
        content = self._current_template_content()
        if not name or not content:
            QMessageBox.warning(self, "提示", "请先选择一个模板。")
            return
        self._open_template_dialog(name, content)

    def _new_template(self) -> None:
        name = self._unique_template_name("新模板")
        self._open_template_dialog(name, DEFAULT_PAGE_TEMPLATE)

    def _open_template_dialog(self, name: str, content: str) -> None:
        dialog = TemplateEditorDialog(
            name, content, list(self._templates), self
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return

        action = dialog.action()
        new_name = dialog.template_name().strip()
        new_content = dialog.template_content()

        if action == "delete":
            if len(self._templates) <= 1:
                QMessageBox.warning(self, "提示", "至少保留一个模板。")
                return
            self._templates.pop(name, None)
            self._selected_template_name = next(iter(self._templates))
            self._log("INFO", f"已删除模板「{name}」。")
        else:
            if not new_name or not new_content.strip():
                QMessageBox.warning(self, "提示", "模板名称和内容不能为空。")
                return
            if new_name != name and new_name in self._templates:
                QMessageBox.warning(
                    self, "提示", f"模板「{new_name}」已存在，请换一个名称。"
                )
                return
            if action == "save" and new_name != name:
                # “保存”同时改名：视为重命名，移除旧名称。
                self._templates.pop(name, None)
            # “另存为”保留原模板，只新增/覆盖新名称。
            self._templates[new_name] = new_content
            self._selected_template_name = new_name
            self._log("INFO", f"已保存模板「{new_name}」。")

        self._refresh_template_combo()
        self._save_settings(reload=False, silent=True)
        self._update_controls()

    def _save_settings(self, reload: bool = False, silent: bool = False) -> None:
        data = dict(self._config_data)
        data.update(
            {
                "confluence_url": self.ed_url.text().strip(),
                "token": self.ed_token.text().strip(),
                "gitlab_url": self.ed_gitlab_url.text().strip(),
                "gitlab_token": self.ed_gitlab_token.text().strip(),
                "gitlab_project": self.ed_gitlab_project.text().strip(),
                "page_title_template": self._title_template,
                "gitlab_milestone_state": self._milestone_state,
                "page_templates": dict(self._templates),
                "selected_template": self._selected_template_name,
                "sql_flow_branch": self.cb_sql_branch.currentText().strip(),
            }
        )
        space_key = self._current_space_key()
        if space_key:
            data["space_key"] = space_key
        if self._selected_parent is not None:
            data["parent_page_id"] = str(self._selected_parent.get("id") or "")
        data.setdefault("auth_type", "pat")
        data.setdefault("verify_ssl", True)
        data.setdefault("timeout", 30)
        data.setdefault("gitlab_verify_ssl", True)
        data.setdefault("gitlab_timeout", 30)

        self._config_data = data
        self._store.data = data
        try:
            self._store.save()
        except OSError as exc:
            if not silent:
                QMessageBox.critical(self, "保存失败", str(exc))
            return

        self._log("INFO", f"配置已保存：{self._store.shared.path}")
        self._set_status("配置已保存")
        if reload and not self._busy and self._gitlab_configured():
            self._load_milestones()

    def on_close(self) -> None:
        self._closing = True
        if not self._initialized:
            # 用户从未打开过该模块，不要凭空创建一份空配置，
            # 否则会挡住下次启动时的旧配置导入。
            return
        self._save_settings(reload=False, silent=True)

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt 接口
        self.on_close()
        super().closeEvent(event)

    def _refresh_connection_from_shared(self) -> None:
        """公共配置可能刚在「公共配置」页被修改，切回本页时同步连接字段。"""
        self._store.reload_shared()
        data = self._store.data
        for key in SHARED_CONFLUENCE_KEYS:
            self._config_data[key] = data.get(key)
        for key in SHARED_GITLAB_KEYS:
            self._config_data[key] = data.get(key)
        self.ed_url.setText(str(data.get("confluence_url") or ""))
        self.ed_token.setText(str(data.get("token") or ""))
        self.ed_gitlab_url.setText(str(data.get("gitlab_url") or ""))
        self.ed_gitlab_token.setText(str(data.get("gitlab_token") or ""))
        self.ed_gitlab_project.setText(str(data.get("gitlab_project") or ""))
        self._update_controls()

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
        legacy = self._store.find_legacy()
        if legacy is not None:
            self._store.import_legacy(legacy)
            try:
                self._store.save()
            except OSError as exc:
                QMessageBox.warning(self, "保存失败", str(exc))
            self._config_data = dict(self._store.data)
            self._apply_config_to_ui()
            self._log("INFO", f"已导入旧版配置：{legacy}")

        if self._store.exists():
            self._log("INFO", "已加载本地配置。")
        else:
            self._log("INFO", "未找到配置文件。")
        QTimer.singleShot(300, self._auto_start)

    def _auto_start(self) -> None:
        if self._closing:
            return
        if self.ed_url.text().strip() and self.ed_token.text().strip():
            self._load_spaces()
        elif self._gitlab_configured():
            self._load_milestones()
        else:
            self._log(
                "INFO",
                "请填写知识库地址/Token，以及 GitLab 地址/Token/项目。",
            )

    def _toggle_token_visibility(self, checked: bool) -> None:
        mode = (
            QLineEdit.EchoMode.Normal
            if checked
            else QLineEdit.EchoMode.Password
        )
        self.ed_token.setEchoMode(mode)
        self.ed_gitlab_token.setEchoMode(mode)

    # ------------------------------------------------------------------
    # 客户端与通用异步
    # ------------------------------------------------------------------
    def _client(self) -> ConfluenceClient:
        url = self.ed_url.text().strip()
        token = self.ed_token.text().strip()
        if not url:
            raise ValueError("请先填写知识库地址")
        if not url.startswith(("http://", "https://")):
            raise ValueError("知识库地址需要以 http:// 或 https:// 开头")
        if not token:
            raise ValueError("请先填写 Token")
        data = self._config_data
        try:
            timeout = int(data.get("timeout") or 30)
        except (TypeError, ValueError):
            timeout = 30
        return ConfluenceClient(
            url,
            token,
            auth_type=str(data.get("auth_type") or "pat"),
            email=str(data.get("email") or ""),
            username=str(data.get("username") or ""),
            password=str(data.get("password") or ""),
            timeout=timeout,
            verify=bool(data.get("verify_ssl", True)),
        )

    def _gitlab_configured(self) -> bool:
        return bool(
            self.ed_gitlab_url.text().strip()
            and self.ed_gitlab_token.text().strip()
            and self.ed_gitlab_project.text().strip()
        )

    def _gitlab_client(self) -> GitLabClient:
        url = self.ed_gitlab_url.text().strip()
        token = self.ed_gitlab_token.text().strip()
        project = self.ed_gitlab_project.text().strip()
        if not url:
            raise ValueError("请先填写 GitLab 地址")
        if not url.startswith(("http://", "https://")):
            raise ValueError("GitLab 地址需要以 http:// 或 https:// 开头")
        if not token:
            raise ValueError("请先填写 GitLab Token")
        if not project:
            raise ValueError("请先填写 GitLab 项目路径")
        data = self._config_data
        try:
            timeout = int(data.get("gitlab_timeout") or 30)
        except (TypeError, ValueError):
            timeout = 30
        return GitLabClient(
            url,
            token,
            timeout=timeout,
            verify=bool(data.get("gitlab_verify_ssl", True)),
        )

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
        if isinstance(exc, (ConfluenceError, GitLabError)):
            message = str(exc)
        else:
            message = f"{type(exc).__name__}: {exc}"
        self._log("ERROR", message)
        self._set_status("操作失败")
        QMessageBox.critical(self, "操作失败", message)

    def _set_busy(self, busy: bool, message: str = "") -> None:
        self._busy = busy
        if busy and message:
            self._set_status(message)
        self._update_controls()

    def _update_controls(self) -> None:
        busy = self._busy
        gitlab_ok = self._gitlab_configured()
        self.btn_test.setEnabled(not busy)
        self.btn_test_gitlab.setEnabled(not busy and gitlab_ok)
        self.btn_refresh_spaces.setEnabled(not busy)
        self.btn_refresh_versions.setEnabled(not busy and gitlab_ok)
        self.cb_version.setEnabled(not busy)
        self.cb_template.setEnabled(not busy)
        self.btn_edit_template.setEnabled(not busy)
        self.btn_new_template.setEnabled(not busy)
        self.cb_sql_branch.setEnabled(not busy)
        self.btn_refresh_sql_branch.setEnabled(not busy and gitlab_ok)
        self.btn_load_issues.setEnabled(
            not busy and self._selected_milestone is not None
        )
        self.btn_create.setEnabled(not busy and self._can_create())
        self.btn_open.setEnabled(bool(self._last_url))

    def _can_create(self) -> bool:
        return bool(
            self.ed_url.text().strip()
            and self.ed_token.text().strip()
            and self._current_space_key()
            and self._selected_parent is not None
            and self.cb_version.currentText().strip()
            and self.ed_title.text().strip()
            and bool(self._current_template_name())
            and bool(self._current_template_content().strip())
            and (
                not self._template_uses_sql_url()
                or bool(self._sql_flow_branch())
            )
            and (
                self._selected_milestone is None
                or self._issue_state == "ready"
            )
        )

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

    def _set_issue_state(self, text: str, color: str) -> None:
        self.lbl_issue_info.setText(text)
        self.lbl_issue_info.setStyleSheet(f"color: {color};")

    # ------------------------------------------------------------------
    # 空间 / 页面
    # ------------------------------------------------------------------
    def _load_spaces(self) -> None:
        if self._busy:
            return
        try:
            client = self._client()
        except ValueError as exc:
            QMessageBox.warning(self, "提示", str(exc))
            return
        self._run_task(
            client.get_spaces,
            self._on_spaces_loaded,
            busy_message="正在加载空间...",
        )

    def _on_spaces_loaded(self, spaces: List[Dict[str, Any]]) -> None:
        self._space_map.clear()
        self._space_display_by_key.clear()
        displays: List[str] = []
        for space in spaces:
            key = str(space.get("key") or "").strip()
            if not key:
                continue
            name = str(space.get("name") or "").strip()
            display = f"{key} | {name}"
            self._space_map[display] = key
            self._space_display_by_key[key] = display
            displays.append(display)
        displays.sort()

        self._log("INFO", f"已加载 {len(displays)} 个空间。")
        if not displays:
            blocker = QSignalBlocker(self.cb_space)
            self.cb_space.clear()
            del blocker
            self._set_status("没有可用空间。")
            self._update_controls()
            return

        expected_key = str(self._config_data.get("space_key") or "")
        target = self._space_display_by_key.get(expected_key)
        if target not in displays:
            target = displays[0]
        index = max(self.cb_space.findText(target), 0)

        blocker = QSignalBlocker(self.cb_space)
        self.cb_space.clear()
        for display in displays:
            self.cb_space.addItem(display, self._space_map[display])
        self.cb_space.setCurrentIndex(index)
        del blocker
        self._on_space_selected(index)

    def _current_space_key(self) -> str:
        data = self.cb_space.currentData()
        if data:
            return str(data)
        display = self.cb_space.currentText().strip()
        return self._space_map.get(display, "")

    def _current_space_display(self) -> str:
        return self.cb_space.currentText().strip()

    def _on_space_selected(self, _index: int) -> None:
        if self._busy:
            return
        self._selected_parent = None
        self._update_selection_info()
        self._update_controls()
        self._load_pages()

    def _load_pages(self) -> None:
        if self._busy:
            return
        space_key = self._current_space_key()
        if not space_key:
            QMessageBox.warning(self, "提示", "请先选择空间。")
            return
        try:
            client = self._client()
        except ValueError as exc:
            QMessageBox.warning(self, "提示", str(exc))
            return
        self._run_task(
            lambda: client.get_pages(space_key),
            self._on_pages_loaded,
            busy_message=f"正在加载 {space_key} 的页面目录...",
        )

    def _on_pages_loaded(self, pages: List[Dict[str, Any]]) -> None:
        self._pages = list(pages)
        self._page_by_id, self._page_children, self._roots = index_pages(
            self._pages
        )
        self._selected_parent = None
        self._update_selection_info()
        self._build_page_tree()
        count = len(self._page_by_id)
        self._log("INFO", f"已加载 {count} 个页面。")
        self._set_status(f"已加载 {count} 个页面，请选择目录。")

        parent_id = str(self._config_data.get("parent_page_id") or "")
        if parent_id and parent_id in self._page_by_id:
            self._select_page(parent_id)

        if not self._milestones and self._gitlab_configured():
            self._load_milestones()
        self._schedule_sql_branches()

    def _build_page_tree(self) -> None:
        query = self.ed_filter.text()
        filtering = bool(query.strip())
        forest = build_forest(self._pages, query)
        self.tree_pages.blockSignals(True)
        self.tree_pages.clear()
        for node in forest:
            item = self._make_tree_item(node, depth=0, expand_all=filtering)
            self.tree_pages.addTopLevelItem(item)
            if filtering:
                self._expand_all(item)
            else:
                item.setExpanded(True)
        self.tree_pages.blockSignals(False)
        self._update_controls()

    def _expand_all(self, item: QTreeWidgetItem) -> None:
        item.setExpanded(True)
        for index in range(item.childCount()):
            self._expand_all(item.child(index))

    def _make_tree_item(
        self, node: PageNode, depth: int, expand_all: bool
    ) -> QTreeWidgetItem:
        page = node.page
        pid = str(page.get("id") or "")
        title = str(page.get("title") or f"页面 {pid}")
        item = QTreeWidgetItem([title])
        item.setData(0, Qt.ItemDataRole.UserRole, pid)
        for child in node.children:
            item.addChild(
                self._make_tree_item(child, depth=depth + 1, expand_all=expand_all)
            )
        return item

    def _apply_page_filter(self, _text: str) -> None:
        self._selected_parent = None
        self._update_selection_info()
        self._build_page_tree()

    def _find_tree_item(self, page_id: str) -> Optional[QTreeWidgetItem]:
        def search(item: QTreeWidgetItem) -> Optional[QTreeWidgetItem]:
            if item.data(0, Qt.ItemDataRole.UserRole) == page_id:
                return item
            for index in range(item.childCount()):
                found = search(item.child(index))
                if found is not None:
                    return found
            return None

        for index in range(self.tree_pages.topLevelItemCount()):
            found = search(self.tree_pages.topLevelItem(index))
            if found is not None:
                return found
        return None

    def _select_page(self, page_id: str) -> None:
        item = self._find_tree_item(page_id)
        if item is None:
            return
        parent = item.parent()
        while parent is not None:
            parent.setExpanded(True)
            parent = parent.parent()
        self.tree_pages.setCurrentItem(item)
        self.tree_pages.scrollToItem(item)
        self._on_page_select()

    def _on_page_select(self) -> None:
        item = self.tree_pages.currentItem()
        if item is None:
            return
        page_id = str(item.data(0, Qt.ItemDataRole.UserRole) or "")
        page = self._page_by_id.get(page_id)
        if page is None:
            return
        self._selected_parent = page
        self._update_selection_info()
        self._update_controls()

    def _update_selection_info(self) -> None:
        space = self._current_space_display() or "未选择"
        parent_title = (
            str(self._selected_parent.get("title") or "")
            if self._selected_parent is not None
            else "未选择"
        )
        self.lbl_selection.setText(f"空间：{space}\n目录：{parent_title}")
        if not self._busy:
            if self._selected_parent is not None:
                key = self._current_space_key() or "—"
                self._set_status(f"空间 {key} / 目录 {parent_title}")

    # ------------------------------------------------------------------
    # SQL 流程分支
    # ------------------------------------------------------------------
    def _sql_flow_branch(self) -> str:
        return self.cb_sql_branch.currentText().strip()

    def _sql_flow_url(self) -> str:
        base = self.ed_gitlab_url.text().strip().rstrip("/")
        branch = self._sql_flow_branch()
        if not base or not branch:
            return ""
        return (
            f"{base}/{SQL_FLOW_PROJECT}/tree/"
            f"{quote(branch, safe='')}"
        )

    def _template_uses_sql_url(self) -> bool:
        return "{{sql_flow_url}}" in self._current_template_content()

    def _schedule_sql_branches(self) -> None:
        if self._closing or self.cb_sql_branch.count() > 0:
            return
        if self._busy:
            QTimer.singleShot(300, self._schedule_sql_branches)
            return
        self._load_sql_branches(silent=True)

    def _load_sql_branches(self, silent: bool = True) -> None:
        if self._busy:
            return
        if not self._gitlab_configured():
            if not silent:
                QMessageBox.warning(
                    self,
                    "提示",
                    "请先填写 GitLab 地址、Token 和项目路径。",
                )
            return
        try:
            client = self._gitlab_client()
        except ValueError as exc:
            if not silent:
                QMessageBox.warning(self, "提示", str(exc))
            return

        current = self._sql_flow_branch()
        self._run_task(
            lambda: client.get_branches(SQL_FLOW_PROJECT),
            lambda raw: self._on_sql_branches_loaded(raw, current),
            on_error=lambda exc: self._on_sql_branches_error(exc, silent),
            busy_message=f"正在加载 {SQL_FLOW_PROJECT} 的分支...",
        )

    def _on_sql_branches_loaded(
        self, raw: List[Dict[str, Any]], previous: str
    ) -> None:
        names: List[str] = []
        default_name = ""
        for item in raw:
            name = str(item.get("name") or "").strip()
            if not name:
                continue
            names.append(name)
            if item.get("default"):
                default_name = name
        unique = sorted(set(names), key=natural_key, reverse=True)
        if default_name in unique:
            unique.remove(default_name)
            unique.insert(0, default_name)

        if not unique:
            self._log(
                "WARNING", f"{SQL_FLOW_PROJECT} 没有可用分支。"
            )
            self._set_status("SQL 流程仓库没有可用分支。")
            self._update_controls()
            return

        saved = str(self._config_data.get("sql_flow_branch") or "")
        if previous in unique:
            chosen = previous
        elif saved in unique:
            chosen = saved
        elif SQL_FLOW_DEFAULT_BRANCH in unique:
            chosen = SQL_FLOW_DEFAULT_BRANCH
        elif default_name:
            chosen = default_name
        else:
            chosen = unique[0]

        blocker = QSignalBlocker(self.cb_sql_branch)
        self.cb_sql_branch.clear()
        for name in unique:
            self.cb_sql_branch.addItem(name)
        self.cb_sql_branch.setEditText(chosen)
        del blocker

        self._log(
            "INFO",
            f"已加载 SQL 流程分支 {len(unique)} 个（{SQL_FLOW_PROJECT}），"
            f"当前使用 {chosen}。",
        )
        self._set_status(f"SQL 流程分支：{chosen}")
        self._update_controls()

    def _on_sql_branches_error(self, exc: Exception, silent: bool) -> None:
        if silent:
            self._log("WARNING", f"加载 SQL 流程分支失败：{exc}")
            return
        self._handle_error(exc)

    # ------------------------------------------------------------------
    # GitLab 版本
    # ------------------------------------------------------------------
    def _load_milestones(self) -> None:
        if self._busy:
            return
        if not self._gitlab_configured():
            QMessageBox.warning(
                self, "提示", "请先填写 GitLab 地址、Token 和项目路径。"
            )
            return
        try:
            client = self._gitlab_client()
        except ValueError as exc:
            QMessageBox.warning(self, "提示", str(exc))
            return

        project = self.ed_gitlab_project.text().strip()
        self._milestone_seq += 1
        seq = self._milestone_seq
        self._milestones = []
        self._milestone_by_title = {}
        self._selected_milestone = None
        self._clear_milestone_data()

        current_version = self.cb_version.currentText().strip()
        blocker = QSignalBlocker(self.cb_version)
        self.cb_version.clear()
        self.cb_version.setEditText(current_version)
        del blocker

        self._set_issue_state("正在加载版本...", TEXT_MUTED)
        self._run_task(
            lambda: client.get_milestones(project),
            lambda raw: self._on_milestones_loaded(seq, project, raw),
            busy_message=f"正在加载 {project} 的 GitLab 版本...",
        )

    def _on_milestones_loaded(
        self, seq: int, project: str, raw: List[Dict[str, Any]]
    ) -> None:
        if seq != self._milestone_seq:
            return
        if project != self.ed_gitlab_project.text().strip():
            return

        milestones = milestone_display_order(raw)
        if self._milestone_state != "all":
            milestones = [
                item
                for item in milestones
                if str(item.get("state") or "") == self._milestone_state
            ]

        by_title: Dict[str, Dict[str, Any]] = {}
        ordered: List[Dict[str, Any]] = []
        for milestone in milestones:
            title = str(milestone.get("title") or "").strip()
            if not title or title in by_title:
                continue
            by_title[title] = milestone
            ordered.append(milestone)

        self._milestones = ordered
        self._milestone_by_title = by_title
        values = list(by_title.keys())

        current_version = self.cb_version.currentText().strip()
        blocker = QSignalBlocker(self.cb_version)
        self.cb_version.clear()
        for value in values:
            self.cb_version.addItem(value)
        del blocker

        self._log("INFO", f"已加载 {len(values)} 个 GitLab 版本（{project}）。")
        if not values:
            self.cb_version.setEditText(current_version)
            self._set_issue_state("没有可用版本", TEXT_MUTED)
            self._set_status(f"{project} 没有可用的 GitLab 版本。")
            self._update_controls()
            self._schedule_sql_branches()
            return

        chosen = current_version if current_version in by_title else values[0]
        blocker = QSignalBlocker(self.cb_version)
        self.cb_version.setEditText(chosen)
        del blocker
        self._select_version(chosen)
        self._schedule_sql_branches()

    def _select_version(self, title: str) -> None:
        milestone = self._milestone_by_title.get(title.strip())
        if milestone is None:
            self._clear_milestone_data()
            self._update_controls()
            return
        self._selected_milestone = milestone
        self._update_title()
        self._update_controls()
        self._load_issues()

    def _on_version_activated(self, _index: int) -> None:
        text = self.cb_version.currentText().strip()
        if text:
            self._select_version(text)

    def _on_version_text_changed(self, text: str) -> None:
        self._update_title()
        if self._selected_milestone is not None:
            current_title = str(
                self._selected_milestone.get("title") or ""
            ).strip()
            if text.strip() != current_title:
                self._clear_milestone_data()
        self._update_controls()

    def _on_version_typed(self) -> None:
        text = self.cb_version.currentText().strip()
        milestone = self._milestone_by_title.get(text)
        if milestone is not None:
            current_id = (
                int(self._selected_milestone.get("id") or 0)
                if self._selected_milestone is not None
                else 0
            )
            if current_id != int(milestone.get("id") or 0):
                self._selected_milestone = milestone
                self._update_title()
                self._update_controls()
                self._load_issues()
        elif self._selected_milestone is not None:
            self._clear_milestone_data()
            self._update_controls()

    def _clear_milestone_data(self) -> None:
        self._issue_seq += 1
        self._selected_milestone = None
        self._issue_rows = []
        self._issue_state = "none"
        self._set_issue_state("未选择 GitLab 版本", TEXT_MUTED)
        self._update_controls()

    def _update_title(self) -> None:
        version = self.cb_version.currentText().strip()
        try:
            title = self._title_template.format(version=version)
        except (KeyError, ValueError) as exc:
            self._log("WARNING", f"页面标题模板无效：{exc}，已回退默认模板。")
            title = DEFAULT_TITLE_TEMPLATE.format(version=version)
        self.ed_title.setText(title)

    # ------------------------------------------------------------------
    # Issue
    # ------------------------------------------------------------------
    def _load_issues(self) -> None:
        if self._busy:
            return
        milestone = self._selected_milestone
        if milestone is None:
            QMessageBox.warning(
                self, "提示", "请先从 GitLab 版本列表选择版本。"
            )
            return
        if not self._gitlab_configured():
            QMessageBox.warning(
                self, "提示", "请先填写 GitLab 地址、Token 和项目路径。"
            )
            return
        try:
            client = self._gitlab_client()
        except ValueError as exc:
            QMessageBox.warning(self, "提示", str(exc))
            return

        project = self.ed_gitlab_project.text().strip()
        milestone_id = int(milestone.get("id") or 0)
        if not milestone_id:
            QMessageBox.critical(
                self, "错误", "该版本缺少里程碑 ID，无法读取 Issue。"
            )
            return
        title = str(milestone.get("title") or "")

        self._issue_seq += 1
        seq = self._issue_seq
        self._issue_rows = []
        self._issue_state = "loading"
        self._set_issue_state("读取中...", TEXT_MUTED)
        self._update_controls()

        def work() -> tuple:
            raw_issues = client.get_milestone_issues(project, milestone_id)
            return seq, milestone_id, title, build_issue_rows(raw_issues)

        self._run_task(
            work,
            self._on_issues_loaded,
            on_error=self._on_issues_error,
            busy_message=f"正在读取「{title}」的 Issue...",
        )

    def _on_issues_loaded(self, payload: tuple) -> None:
        seq, milestone_id, title, rows = payload
        if seq != self._issue_seq:
            return
        if self._selected_milestone is None:
            return
        if int(self._selected_milestone.get("id") or 0) != milestone_id:
            return

        self._issue_rows = rows
        self._issue_state = "ready"
        if rows:
            self._set_issue_state(f"共 {len(rows)} 条 Issue", GOLD)
        else:
            self._set_issue_state("该版本没有关联 Issue", TEXT_MUTED)
        self._log("INFO", f"GitLab 版本「{title}」：{len(rows)} 个 Issue。")
        self._set_status(f"已读取 {len(rows)} 个 Issue。")
        self._update_controls()
        self._schedule_sql_branches()

    def _on_issues_error(self, exc: Exception) -> None:
        self._issue_rows = []
        self._issue_state = "error"
        self._set_issue_state("读取失败", RED)
        self._update_controls()
        self._handle_error(exc)

    # ------------------------------------------------------------------
    # 创建 / 打开
    # ------------------------------------------------------------------
    def _create_page(self) -> None:
        if self._busy:
            return
        if self._selected_milestone is not None and self._issue_state != "ready":
            QMessageBox.warning(
                self,
                "提示",
                "请先读取该版本的 Issue，读取完成后再创建页面。",
            )
            return
        if not self._can_create():
            QMessageBox.warning(
                self,
                "提示",
                "请先选择空间、目录和模板，并填写版本/标题/SQL 分支。",
            )
            return

        space_key = self._current_space_key()
        title = self.ed_title.text().strip()
        parent = self._selected_parent or {}
        parent_id = str(parent.get("id") or "")
        parent_title = str(parent.get("title") or "")
        issue_rows = list(self._issue_rows)
        milestone_title = (
            str(self._selected_milestone.get("title") or "")
            if self._selected_milestone is not None
            else ""
        )
        template_name = self._current_template_name()
        template_content = self._current_template_content()
        sql_flow_branch = self._sql_flow_branch()
        sql_flow_url = self._sql_flow_url()

        try:
            client = self._client()
        except ValueError as exc:
            QMessageBox.warning(self, "提示", str(exc))
            return

        self._run_task(
            lambda: client.find_page_by_title(space_key, title),
            lambda existing: self._on_existing_checked(
                existing,
                client,
                space_key,
                title,
                parent_id,
                parent_title,
                issue_rows,
                milestone_title,
                template_name,
                template_content,
                sql_flow_branch,
                sql_flow_url,
            ),
            busy_message="正在检查同名页面...",
        )

    def _on_existing_checked(
        self,
        existing: Optional[Dict[str, Any]],
        client: ConfluenceClient,
        space_key: str,
        title: str,
        parent_id: str,
        parent_title: str,
        issue_rows: List[tuple],
        milestone_title: str,
        template_name: str,
        template_content: str,
        sql_flow_branch: str,
        sql_flow_url: str,
    ) -> None:
        if existing:
            url = client.page_url(existing)
            answer = QMessageBox.question(
                self,
                "页面已存在",
                f"空间 {space_key} 中已存在同名页面：\n{title}\n\n"
                "是否打开已有页面？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer == QMessageBox.StandardButton.Yes:
                QDesktopServices.openUrl(QUrl(url))
            self._set_status("已存在同名页面，未重复创建。")
            self._log("INFO", "已存在同名页面，未重复创建。")
            return

        context: Dict[str, Any] = {
            "client": client,
            "space_key": space_key,
            "title": title,
            "parent_id": parent_id,
            "parent_title": parent_title,
            "issue_rows": issue_rows,
            "milestone_title": milestone_title,
            "template_name": template_name,
            "template_content": template_content,
            "sql_flow_branch": sql_flow_branch,
            "sql_flow_url": sql_flow_url,
            "version_text": self.cb_version.currentText().strip(),
        }
        if "{{release_services}}" not in (template_content or ""):
            self._confirm_and_create(context, None, "")
            return
        self._check_release_services(context)

    def _check_release_services(self, context: Dict[str, Any]) -> None:
        """在后台查询 feature 分支变更，结果带入确认框。"""
        try:
            git_client = self._gitlab_client()
        except ValueError as exc:
            self._confirm_and_create(context, [], f"GitLab 未配置：{exc}")
            return

        prev_date, current_date = resolve_version_window(
            self._milestones,
            self._selected_milestone,
            str(context.get("version_text") or ""),
        )
        if current_date is None:
            self._confirm_and_create(context, [], "未能从版本名称解析日期")
            return
        if prev_date is None:
            self._confirm_and_create(context, [], "未找到上一版本日期")
            return

        notes: List[str] = []

        def work() -> tuple:
            services = collect_release_services(
                git_client,
                since_date=prev_date,
                until_date=current_date,
                log_fn=notes.append,
            )
            return services, list(notes)

        self._run_task(
            work,
            lambda payload: self._on_release_services_checked(
                context, payload[0], payload[1], ""
            ),
            on_error=lambda exc: self._on_release_services_checked(
                context, [], list(notes), f"获取失败：{exc}"
            ),
            busy_message="正在检测 feature 分支变更...",
        )

    def _on_release_services_checked(
        self,
        context: Dict[str, Any],
        services: List[ReleaseService],
        notes: List[str],
        error: str,
    ) -> None:
        for note in notes:
            self._log("INFO", note)
        if error:
            self._log("WARNING", f"获取发版服务失败：{error}")
        self._confirm_and_create(context, services, error)

    def _confirm_and_create(
        self,
        context: Dict[str, Any],
        release_services: Optional[List[ReleaseService]],
        release_error: str,
    ) -> None:
        client: ConfluenceClient = context["client"]
        space_key = str(context["space_key"])
        title = str(context["title"])
        parent_id = str(context["parent_id"])
        parent_title = str(context["parent_title"])
        issue_rows: List[tuple] = list(context["issue_rows"])
        milestone_title = str(context["milestone_title"])
        template_name = str(context["template_name"])
        template_content = str(context["template_content"])
        sql_flow_branch = str(context["sql_flow_branch"])
        sql_flow_url = str(context["sql_flow_url"])
        version_text = str(context["version_text"])

        if milestone_title:
            issue_text = (
                f"GitLab 版本：{milestone_title}\n"
                f"Issue：{len(issue_rows)} 条\n"
            )
            empty_message = "该版本没有关联 Issue。"
        else:
            issue_text = "GitLab 版本：未选择\nIssue：未读取（表格为空）\n"
            empty_message = "未选择 GitLab 版本，Issue 表为空。"

        if release_services is None:
            release_text = ""
        elif release_services:
            names = "、".join(service.name for service in release_services)
            release_text = f"发版服务：{names}\n"
        elif release_error:
            release_text = f"发版服务：获取失败（{release_error}）\n"
        else:
            release_text = "发版服务：本次版本无变更\n"

        confirm = (
            f"空间：{space_key}\n"
            f"父页面：{parent_title}\n"
            f"{issue_text}"
            f"{release_text}"
            f"标题：{title}\n"
            f"模板：{template_name}\n"
            f"SQL 流程分支：{sql_flow_branch or '未选择'}\n\n"
            "将使用所选模板创建知识库页面，是否继续？"
        )
        answer = QMessageBox.question(
            self,
            "确认创建",
            confirm,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            self._set_status("已取消创建。")
            return

        service_rows = (
            None
            if release_services is None
            else [service.table_row() for service in release_services]
        )
        if release_services is None:
            release_empty = DEFAULT_RELEASE_SERVICES_EMPTY
        elif release_error:
            release_empty = f"未能获取发版服务：{release_error}"
        else:
            release_empty = DEFAULT_RELEASE_SERVICES_EMPTY

        storage = render_release_template(
            template_content,
            issue_rows=issue_rows,
            issue_empty_message=empty_message,
            version=milestone_title or version_text,
            title=title,
            sql_flow_url=sql_flow_url,
            release_services=service_rows,
            release_empty_message=release_empty,
        )
        self._log(
            "INFO",
            f"使用模板「{template_name}」生成页面，Issue {len(issue_rows)} 条，"
            f"SQL 流程分支 {sql_flow_branch or '未选择'}。",
        )
        if release_services:
            self._log(
                "INFO",
                "发版服务："
                + "、".join(
                    f"{service.name}({service.branch})"
                    for service in release_services
                ),
            )

        def work() -> tuple:
            page = client.create_page(
                space_key, title, storage, parent_id=parent_id
            )
            return page, client.page_url(page)

        self._run_task(
            work,
            self._on_page_created,
            busy_message="正在创建知识库页面...",
        )

    def _on_page_created(self, payload: tuple) -> None:
        page, url = payload
        self._last_page = page
        self._last_url = url
        self._log("SUCCESS", f"已创建页面：{url}")
        self._set_status(f"页面已创建：{url}")
        self._update_controls()
        QMessageBox.information(self, "创建成功", f"页面已创建：\n{url}")
        QDesktopServices.openUrl(QUrl(url))

    def _open_last_page(self) -> None:
        if self._last_url:
            QDesktopServices.openUrl(QUrl(self._last_url))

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
            name = str(
                user.get("displayName") or user.get("username") or "未知用户"
            )
            self._log("SUCCESS", f"连接成功：{name}")
            self._set_status(f"连接成功：{name}")
            QMessageBox.information(
                self, "连接成功", f"知识库连接正常。\n当前用户：{name}"
            )

        self._run_task(
            client.get_current_user,
            done,
            busy_message="正在测试连接...",
        )

    def _test_gitlab(self) -> None:
        if self._busy:
            return
        try:
            client = self._gitlab_client()
        except ValueError as exc:
            QMessageBox.warning(self, "提示", str(exc))
            return

        def done(user: Dict[str, Any]) -> None:
            name = str(user.get("name") or user.get("username") or "未知用户")
            self._log("SUCCESS", f"GitLab 连接成功：{name}")
            self._set_status(f"GitLab 连接成功：{name}")
            QMessageBox.information(
                self,
                "GitLab 连接成功",
                f"GitLab 连接正常。\n当前用户：{name}",
            )

        self._run_task(
            client.get_current_user,
            done,
            busy_message="正在测试 GitLab...",
        )
