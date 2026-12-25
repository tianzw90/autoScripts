"""提示词工坊模块（ContextForge Desktop 融合版）：统一入口与状态协调。"""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional, Tuple

from PySide6.QtCore import QSignalBlocker, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QButtonGroup,
    QComboBox,
    QHBoxLayout,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from niuma.modules.forge.engine import BizEngine
from niuma.modules.forge.hotkey import GlobalHotkey
from niuma.modules.forge.llm import LlmGateway
from niuma.modules.forge.mcp_server import LocalMcpServer
from niuma.modules.forge.store import ForgeStore, default_db_path
from niuma.modules.forge.views.biz_history import BizHistoryPage
from niuma.modules.forge.views.biz_workshop import BizWorkshopPage
from niuma.modules.forge.views.common import clear_layout, muted_label
from niuma.modules.forge.views.glossary import GlossaryPage
from niuma.modules.forge.views.mcp_dialog import McpConfigDialog
from niuma.modules.forge.views.project_hub import ProjectHubPage
from niuma.modules.forge.views.rule_studio import RuleStudioPage
from niuma.modules.forge.views.settings import SettingsPage
from niuma.modules.forge.views.task_assembler import TaskAssemblerPage
from niuma.ui.theme import GREEN, RED

LogFn = Callable[[str, str], None]

BIZ_PAGES: List[Tuple[str, str]] = [
    ("biz_workshop", "转译工坊"),
    ("biz_history", "历史规范单"),
    ("glossary", "业务词典"),
    ("settings", "设置"),
]

DEV_PAGES: List[Tuple[str, str]] = [
    ("project_hub", "本地仓库总览"),
    ("rule_studio", "规则工坊"),
    ("task_assembler", "任务装配台"),
    ("glossary", "业务词典"),
    ("settings", "设置"),
]


class ForgeModule(QWidget):
    """提示词工坊：业务模式（转译 / 历史 / 词典）+ 研发模式（仓库 / 规则 / 装配）+ 设置。"""

    projects_changed = Signal()
    current_project_changed = Signal(object)
    settings_changed = Signal()
    mcp_status_changed = Signal()

    def __init__(
        self,
        log_fn: LogFn,
        parent: Optional[QWidget] = None,
        db_path: Optional[str] = None,
    ) -> None:
        super().__init__(parent)
        self.log_fn = log_fn
        self.store = ForgeStore(db_path if db_path is not None else default_db_path())
        self.gateway = LlmGateway(self.store)
        self.engine = BizEngine(self.store, self.gateway)
        self.mcp = LocalMcpServer(self.store, self.gateway)
        self.hotkey = GlobalHotkey(self)
        self._workers: List[Any] = []
        self._closed = False
        self._glossary_prefer_project = False

        self.settings: Dict[str, Any] = self.store.get_settings()
        self.projects: List[Dict[str, Any]] = []
        self.current_project_id: Optional[int] = None
        self.mcp_status: Dict[str, Any] = self.mcp.get_status()
        self._current_page = ""
        self._current_mode = "biz"
        self._pages: Dict[str, QWidget] = {}
        self._nav_group: Optional[QButtonGroup] = None
        self._nav_buttons: List[QPushButton] = []

        self._build_ui()
        self._refresh_project_combo()
        self._update_footer()

        # 快捷键信号在主线程触发
        self.hotkey.triggered.connect(self.activate_biz_workshop)

        # 启动 MCP 服务（失败不阻塞界面，状态栏与设置页展示错误）
        self.mcp.start(int((self.settings.get("mcp") or {}).get("port") or 17890))
        self.mcp_status = self.mcp.get_status()

        # 初始数据
        self.refresh_projects()
        saved_project = (self.settings.get("ui") or {}).get("currentProjectId")
        if saved_project is not None and any(p["id"] == saved_project for p in self.projects):
            self.current_project_id = int(saved_project)
            self.current_project_changed.emit(self.current_project_id)

        # 注册全局快捷键
        ok, err = self.apply_hotkey()
        if not ok and err:
            self.log_fn("WARNING", f"全局快捷键未启用：{err}")

        initial_mode = str((self.settings.get("ui") or {}).get("mode") or "biz")
        self._rebuild_subnav()
        self.set_mode(initial_mode, persist=False)

        mcp_text = (
            f"运行中（{self.mcp_status.get('endpoint')}）" if self.mcp_status.get("running") else "未运行"
        )
        summary = (
            f"提示词工坊已加载：{len(self.projects)} 个仓库项目、"
            f"{len(self.store.list_spec_summaries())} 条规范单；MCP 服务{mcp_text}。"
        )
        # 延迟到主窗口构造完成后再写日志，确保运行日志窗口已就绪
        QTimer.singleShot(0, lambda msg=summary: self.log_fn("INFO", msg))

    # ------------------------------------------------------------------
    # 界面
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(8)

        top = QHBoxLayout()
        top.setSpacing(8)
        self.btn_mode_biz = QPushButton("业务模式")
        self.btn_mode_dev = QPushButton("研发模式")
        self._mode_group = QButtonGroup(self)
        self._mode_group.setExclusive(True)
        for btn, mode in ((self.btn_mode_biz, "biz"), (self.btn_mode_dev, "dev")):
            btn.setObjectName("segmentButton")
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _=False, m=mode: self.set_mode(m))
            self._mode_group.addButton(btn)
            top.addWidget(btn)
        top.addStretch(1)
        top.addWidget(muted_label("当前项目", wrap=False))
        self.cb_project = QComboBox()
        self.cb_project.setMinimumWidth(280)
        self.cb_project.currentIndexChanged.connect(self._on_project_combo_changed)
        top.addWidget(self.cb_project)
        outer.addLayout(top)

        self._subnav_host = QWidget()
        self._subnav_layout = QHBoxLayout(self._subnav_host)
        self._subnav_layout.setContentsMargins(0, 0, 0, 0)
        self._subnav_layout.setSpacing(4)
        outer.addWidget(self._subnav_host)

        self.stack = QStackedWidget()
        self._pages = {
            "biz_workshop": BizWorkshopPage(self),
            "biz_history": BizHistoryPage(self),
            "glossary": GlossaryPage(self),
            "project_hub": ProjectHubPage(self),
            "rule_studio": RuleStudioPage(self),
            "task_assembler": TaskAssemblerPage(self),
            "settings": SettingsPage(self),
        }
        for page in self._pages.values():
            self.stack.addWidget(page)
        outer.addWidget(self.stack, 1)

        footer = QHBoxLayout()
        footer.setSpacing(8)
        self.lbl_model = muted_label("模型：未配置模型", wrap=False)
        footer.addWidget(self.lbl_model)
        footer.addStretch(1)
        self.btn_mcp_status = QPushButton("● MCP: 未运行")
        self.btn_mcp_status.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_mcp_status.setToolTip("查看 MCP 配置指引")
        self.btn_mcp_status.clicked.connect(self._open_mcp_dialog)
        footer.addWidget(self.btn_mcp_status)
        outer.addLayout(footer)

    # ------------------------------------------------------------------
    # 模式与子页面导航
    # ------------------------------------------------------------------
    def _pages_for_mode(self, mode: Optional[str] = None) -> List[Tuple[str, str]]:
        mode = mode or self._current_mode
        return BIZ_PAGES if mode == "biz" else DEV_PAGES

    def _rebuild_subnav(self) -> None:
        clear_layout(self._subnav_layout)
        if self._nav_group is not None:
            self._nav_group.deleteLater()
        self._nav_group = QButtonGroup(self)
        self._nav_group.setExclusive(True)
        self._nav_buttons = []
        for key, label in self._pages_for_mode():
            btn = QPushButton(label)
            btn.setObjectName("subNavButton")
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _=False, k=key: self.show_page(k))
            self._nav_group.addButton(btn)
            self._subnav_layout.addWidget(btn)
            self._nav_buttons.append(btn)
        self._subnav_layout.addStretch(1)

    def _apply_mode(self, mode: str, persist: bool = True) -> None:
        if mode not in ("biz", "dev"):
            mode = "biz"
        if mode != self._current_mode:
            self._current_mode = mode
            if persist:
                self.settings = self.store.save_settings({"ui": {"mode": mode}})
                self.settings_changed.emit()
            self._rebuild_subnav()
        self.btn_mode_biz.setChecked(mode == "biz")
        self.btn_mode_dev.setChecked(mode == "dev")

    def set_mode(self, mode: str, persist: bool = True) -> None:
        self._apply_mode(mode, persist)
        keys = [k for k, _ in self._pages_for_mode()]
        target = self._current_page if self._current_page in keys else keys[0]
        self.show_page(target)

    def showEvent(self, event) -> None:  # noqa: N802 - Qt 接口
        super().showEvent(event)
        if self._closed:
            return
        # 公共配置里的 AI API Key 可能已被修改，切回本模块时刷新
        self.refresh_settings()
        if self._current_page == "settings":
            page = self._pages.get("settings")
            on_show = getattr(page, "on_show", None)
            if callable(on_show):
                on_show()

    def show_page(self, key: str) -> None:
        page = self._pages.get(key)
        if page is None:
            return
        pages = self._pages_for_mode()
        if key not in [k for k, _ in pages]:
            other = "dev" if self._current_mode == "biz" else "biz"
            if key in [k for k, _ in self._pages_for_mode(other)]:
                self._apply_mode(other, persist=True)
                pages = self._pages_for_mode()
            else:
                return
        self._current_page = key
        self.stack.setCurrentWidget(page)
        for btn, (nav_key, _label) in zip(self._nav_buttons, pages):
            btn.setChecked(nav_key == key)
        on_show = getattr(page, "on_show", None)
        if callable(on_show):
            on_show()

    def page(self, key: str) -> Optional[QWidget]:
        return self._pages.get(key)

    def current_mode(self) -> str:
        return self._current_mode

    def current_page_key(self) -> str:
        return self._current_page

    # ------------------------------------------------------------------
    # 全局快捷键唤起
    # ------------------------------------------------------------------
    def activate_biz_workshop(self, _from_window: bool = False) -> None:
        win = self.window()
        if not _from_window and win is not None and hasattr(win, "show_forge_business"):
            win.show_forge_business()
            return
        self._apply_mode("biz", persist=True)
        self.show_page("biz_workshop")
        self.notify("INFO", "已唤起业务转译，可在「转译工坊」中一键填入剪贴板内容")

    # ------------------------------------------------------------------
    # 项目状态
    # ------------------------------------------------------------------
    def current_project(self) -> Optional[Dict[str, Any]]:
        if self.current_project_id is None:
            return None
        return next((p for p in self.projects if p["id"] == self.current_project_id), None)

    def refresh_projects(self) -> None:
        try:
            self.projects = self.store.list_projects()
        except Exception as exc:  # noqa: BLE001
            self.projects = []
            self.notify("ERROR", f"加载项目列表失败：{exc}")
        ids = {p["id"] for p in self.projects}
        changed = False
        if self.current_project_id is not None and self.current_project_id not in ids:
            self.current_project_id = None
            changed = True
        self.projects_changed.emit()
        if changed:
            self.current_project_changed.emit(self.current_project_id)

    def set_current_project(self, project_id: Optional[int]) -> None:
        if project_id is not None and not any(p["id"] == project_id for p in self.projects):
            try:
                self.projects = self.store.list_projects()
            except Exception:
                pass
            self.projects_changed.emit()
        self.current_project_id = project_id
        self.settings.setdefault("ui", {})["currentProjectId"] = project_id
        try:
            self.store.save_settings({"ui": {"currentProjectId": project_id}})
        except Exception:
            pass
        self._refresh_project_combo()
        self.current_project_changed.emit(self.current_project_id)

    def _refresh_project_combo(self) -> None:
        with QSignalBlocker(self.cb_project):
            self.cb_project.clear()
            self.cb_project.addItem("未选择项目（仅全局词典）", None)
            for project in self.projects:
                self.cb_project.addItem(project["name"], project["id"])
            if self.current_project_id is None:
                idx = 0
            else:
                idx = self.cb_project.findData(self.current_project_id)
                if idx < 0:
                    idx = 0
            self.cb_project.setCurrentIndex(idx)
        self.cb_project.setEnabled(bool(self.projects))

    def _on_project_combo_changed(self, index: int) -> None:
        if index < 0:
            return
        project_id = self.cb_project.itemData(index)
        self.set_current_project(int(project_id) if project_id is not None else None)

    # ------------------------------------------------------------------
    # 设置与 MCP
    # ------------------------------------------------------------------
    def refresh_settings(self) -> None:
        self.settings = self.store.get_settings()
        self._update_footer()

    def save_settings(self, patch: Dict[str, Any]) -> Dict[str, Any]:
        self.settings = self.store.save_settings(patch)
        self._update_footer()
        self.settings_changed.emit()
        return self.settings

    def model_summary(self) -> str:
        llm = self.settings.get("llm") or {}
        profiles = llm.get("profiles") or []
        if not profiles:
            return "未配置模型"
        strong = next((p for p in profiles if p.get("id") == llm.get("strongProfileId")), None) or profiles[0]
        fast = next((p for p in profiles if p.get("id") == llm.get("fastProfileId")), None) or profiles[0]

        def name_of(profile: Dict[str, Any]) -> str:
            return str(profile.get("name") or profile.get("modelName") or "未命名")

        if strong.get("id") == fast.get("id"):
            return name_of(strong)
        return f"强：{name_of(strong)} ｜ 快：{name_of(fast)}"

    def _update_footer(self) -> None:
        self.lbl_model.setText(f"模型：{self.model_summary()}")
        status = self.mcp_status or {}
        running = bool(status.get("running"))
        if running:
            self.btn_mcp_status.setText(f"● MCP: 运行中 (127.0.0.1:{status.get('port', 17890)})")
            color = GREEN
        else:
            self.btn_mcp_status.setText("● MCP: 未运行")
            color = RED
        self.btn_mcp_status.setStyleSheet(
            f"QPushButton {{ background-color: transparent; border: none; color: {color}; font-weight: 600; padding: 2px 6px; }}"
            "QPushButton:hover { text-decoration: underline; }"
        )

    def restart_mcp(self, port: int) -> Dict[str, Any]:
        self.mcp.start(int(port))
        self.mcp_status = self.mcp.get_status()
        if self.mcp_status.get("running"):
            self.settings = self.store.save_settings({"mcp": {"port": int(port)}})
            self.settings_changed.emit()
        self._update_footer()
        self.mcp_status_changed.emit()
        return self.mcp_status

    def apply_hotkey(self) -> Tuple[bool, str]:
        shortcut = self.settings.get("shortcut") or {}
        ok, error = self.hotkey.apply(
            bool(shortcut.get("enabled", True)), str(shortcut.get("accelerator") or "")
        )
        if not ok and error:
            self.log_fn("WARNING", error)
        return ok, error

    def _open_mcp_dialog(self) -> None:
        McpConfigDialog(self, self).exec()

    # ------------------------------------------------------------------
    # 提示与关闭
    # ------------------------------------------------------------------
    def notify(self, level: str, message: str) -> None:
        try:
            self.log_fn(level, message)
        except Exception:
            pass
        win = self.window()
        if win is not None and hasattr(win, "statusBar"):
            try:
                status_bar = win.statusBar()
                if status_bar is not None:
                    status_bar.showMessage(message, 6000)
            except Exception:
                pass

    def on_close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self.hotkey.unregister()
        except Exception:
            pass
        try:
            self.mcp.stop()
        except Exception:
            pass
        try:
            self.store.close()
        except Exception:
            pass
