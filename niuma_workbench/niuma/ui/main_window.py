"""牛马工作台主窗口：左侧模块导航 + 中央模块工作区 + 底部运行日志。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from html import escape
from pathlib import Path
from typing import Callable, List, Optional

from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication, QIcon
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMenu,
    QPushButton,
    QStackedWidget,
    QSystemTrayIcon,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from niuma.modules.appconfig.module import AppConfigModule
from niuma.modules.confluence.module import ConfluenceModule
from niuma.modules.contract.module import ContractModule
from niuma.modules.dbdiff.module import DbDiffModule
from niuma.modules.forge.module import ForgeModule
from niuma.modules.issue.module import IssueModule
from niuma.modules.sqlbook.module import SqlBookModule
from niuma.paths import app_icon_path, logs_dir
from niuma.ui.theme import GREEN, GOLD, RED, TEXT, TEXT_MUTED, mark_kind
from niuma.version import APP_NAME, APP_VERSION


LogFn = Callable[[str, str], None]

LOG_COLORS = {
    "INFO": TEXT_MUTED,
    "WARNING": GOLD,
    "ERROR": RED,
    "SUCCESS": GREEN,
}


@dataclass(frozen=True)
class ModuleSpec:
    number: str
    key: str
    title: str
    subtitle: str
    factory: Callable[[LogFn], QWidget]


class MainWindow(QMainWindow):
    """统一工作台主窗口（1440 x 900）。"""

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.setWindowIcon(QIcon(str(app_icon_path())))
        self.resize(1440, 900)
        self.setMinimumSize(1200, 760)
        self.setWindowState(
            self.windowState() | Qt.WindowState.WindowMaximized
        )

        self._log_file = logs_dir() / "workbench.log"
        self._specs: List[ModuleSpec] = [
            ModuleSpec(
                "01",
                "contract",
                "合同下发",
                "合同 / 订单 / 框架协议自动下发",
                ContractModule,
            ),
            ModuleSpec(
                "02",
                "confluence",
                "知识库发布",
                "按版本生成知识库发布页",
                ConfluenceModule,
            ),
            ModuleSpec(
                "03",
                "issue",
                "版本 Issue 汇总",
                "按里程碑汇总 Issue 并生成报告",
                IssueModule,
            ),
            ModuleSpec(
                "04",
                "dbdiff",
                "数据库备份与对比",
                "版本快照 · 增量导出 · 跨库结构与数据对比",
                DbDiffModule,
            ),
            ModuleSpec(
                "05",
                "sqlbook",
                "常用 SQL 管理",
                "分类收藏 · 搜索 · 一键复制常用 SQL",
                SqlBookModule,
            ),
            ModuleSpec(
                "06",
                "forge",
                "提示词工坊",
                "口语需求转规范 · 仓库规则编译 · 研发提示词装配",
                ForgeModule,
            ),
            ModuleSpec(
                "07",
                "appconfig",
                "公共配置",
                "知识库 · GitLab · AI API Key 统一配置，各模块共享读取",
                AppConfigModule,
            ),
        ]
        self._nav_buttons: List[QPushButton] = []
        self._pages: List[QWidget] = []
        self._tray_icon: Optional[QSystemTrayIcon] = None
        self._tray_menu: Optional[QMenu] = None

        self._init_ui()
        self._setup_tray_icon()
        self._switch_page(0)
        self._nav_buttons[0].setChecked(True)
        self.append_log("INFO", f"{APP_NAME} v{APP_VERSION} 启动完成。")

    # ------------------------------------------------------------------
    # 界面构建
    # ------------------------------------------------------------------
    def _init_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        outer = QHBoxLayout(central)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        outer.addWidget(self._build_sidebar())
        outer.addWidget(self._build_workspace(), 1)

        status = self.statusBar()
        status.setSizeGripEnabled(False)
        self.lbl_status = QLabel("就绪")
        status.addWidget(self.lbl_status)
        status.addPermanentWidget(QLabel(f"v{APP_VERSION} · PySide6 统一工作台"))

    def _setup_tray_icon(self) -> None:
        """在 Windows 通知区域显示应用图标。"""
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        icon = QIcon(str(app_icon_path()))
        if icon.isNull():
            return
        self._tray_icon = QSystemTrayIcon(icon, self)
        self._tray_icon.setToolTip(APP_NAME)
        self._tray_menu = QMenu(self)
        show_action = self._tray_menu.addAction("显示牛马工作台")
        show_action.triggered.connect(self._show_from_tray)
        forge_action = self._tray_menu.addAction("提示词转译（Alt+Shift+P）")
        forge_action.triggered.connect(self.show_forge_business)
        self._tray_menu.addSeparator()
        quit_action = self._tray_menu.addAction("退出")
        quit_action.triggered.connect(self.close)
        self._tray_icon.setContextMenu(self._tray_menu)
        self._tray_icon.activated.connect(self._on_tray_activated)
        self._tray_icon.show()

    def _show_from_tray(self) -> None:
        if self.isMinimized():
            self.showNormal()
        else:
            self.show()
        self.raise_()
        self.activateWindow()

    def _on_tray_activated(
        self, reason: QSystemTrayIcon.ActivationReason
    ) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self._show_from_tray()

    def _build_sidebar(self) -> QWidget:
        sidebar = QWidget()
        sidebar.setObjectName("sidebar")
        sidebar.setFixedWidth(248)
        side = QVBoxLayout(sidebar)
        side.setContentsMargins(18, 22, 18, 16)
        side.setSpacing(8)

        kicker = QLabel("NIUMA · WORKBENCH")
        kicker.setObjectName("brandSubtitle")
        title = QLabel("牛马工作台")
        title.setObjectName("brandTitle")
        subtitle = QLabel("合同 · 知识库 · Issue · 数据库 · 提示词")
        subtitle.setObjectName("brandSubtitle")
        subtitle.setWordWrap(True)

        side.addWidget(kicker)
        side.addWidget(title)
        side.addWidget(subtitle)
        side.addSpacing(10)

        divider = QFrame()
        divider.setObjectName("divider")
        divider.setFrameShape(QFrame.Shape.HLine)
        side.addWidget(divider)
        side.addSpacing(10)

        self.nav_group = QButtonGroup(self)
        self.nav_group.setExclusive(True)
        for idx, spec in enumerate(self._specs):
            btn = QPushButton(f"{spec.number}    {spec.title}")
            btn.setObjectName("navButton")
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setMinimumHeight(44)
            btn.setToolTip(spec.subtitle)
            btn.clicked.connect(lambda _=False, i=idx: self._switch_page(i))
            self.nav_group.addButton(btn, idx)
            side.addWidget(btn)
            self._nav_buttons.append(btn)

        side.addStretch()
        footer = QLabel(f"v{APP_VERSION} · 六引擎统一客户端")
        footer.setObjectName("footer")
        side.addWidget(footer)
        return sidebar

    def _build_workspace(self) -> QWidget:
        workspace = QWidget()
        layout = QVBoxLayout(workspace)
        layout.setContentsMargins(20, 14, 20, 8)
        layout.setSpacing(10)

        header = QHBoxLayout()
        header.setSpacing(12)
        title_box = QVBoxLayout()
        title_box.setSpacing(2)
        self.lbl_page_title = QLabel("")
        self.lbl_page_title.setObjectName("sectionTitle")
        self.lbl_page_title.setStyleSheet("font-size: 20px; font-weight: 700;")
        self.lbl_page_subtitle = QLabel("")
        self.lbl_page_subtitle.setObjectName("brandSubtitle")
        title_box.addWidget(self.lbl_page_title)
        title_box.addWidget(self.lbl_page_subtitle)
        header.addLayout(title_box)
        header.addStretch()
        self.lbl_ready = QLabel("● 本地运行")
        self.lbl_ready.setStyleSheet(f"color: {GREEN}; font-weight: 600;")
        header.addWidget(self.lbl_ready)
        layout.addLayout(header)

        self.stack = QStackedWidget()
        for spec in self._specs:
            page = spec.factory(self.append_log)
            self._pages.append(page)
            self.stack.addWidget(page)
        layout.addWidget(self.stack, 1)

        log_bar = QHBoxLayout()
        log_bar.setSpacing(6)
        log_title = QLabel("运行日志")
        log_title.setObjectName("sectionTitle")
        self.btn_toggle_log = QPushButton("▾ 收起")
        self.btn_toggle_log.setCheckable(True)
        self.btn_toggle_log.setToolTip("折叠 / 展开底部运行日志")
        mark_kind(self.btn_toggle_log, "ghost")
        self.btn_toggle_log.clicked.connect(self._toggle_log_console)
        self.btn_clear_log = QPushButton("清空")
        self.btn_clear_log.setToolTip("清空当前日志窗口（不影响日志文件）")
        mark_kind(self.btn_clear_log, "ghost")
        self.btn_clear_log.clicked.connect(lambda: self.log_console.clear())
        log_bar.addWidget(log_title)
        log_bar.addWidget(self.btn_toggle_log)
        log_bar.addStretch()
        log_bar.addWidget(self.btn_clear_log)
        layout.addLayout(log_bar)

        self.log_console = QTextEdit()
        self.log_console.setObjectName("logConsole")
        self.log_console.setReadOnly(True)
        self.log_console.setUndoRedoEnabled(False)
        self.log_console.setFixedHeight(120)
        layout.addWidget(self.log_console)

        # 默认收起运行日志，给模块内容留出更多高度。
        self.log_console.setVisible(False)
        self.btn_clear_log.setVisible(False)
        self.btn_toggle_log.setChecked(True)
        self.btn_toggle_log.setText("▴ 展开")
        return workspace

    # ------------------------------------------------------------------
    # 交互
    # ------------------------------------------------------------------
    def _switch_page(self, idx: int) -> None:
        if idx < 0 or idx >= len(self._specs):
            return
        spec = self._specs[idx]
        self.stack.setCurrentIndex(idx)
        self.lbl_page_title.setText(spec.title)
        self.lbl_page_subtitle.setText(spec.subtitle)
        self.lbl_status.setText(f"当前模块：{spec.title}")

    def show_forge_business(self) -> None:
        """切换到提示词工坊并进入业务转译工坊（供托盘菜单与全局快捷键调用）。"""
        idx = next((i for i, spec in enumerate(self._specs) if spec.key == "forge"), None)
        if idx is None:
            return
        self._nav_buttons[idx].setChecked(True)
        self._switch_page(idx)
        self._show_from_tray()
        page = self._pages[idx]
        activate = getattr(page, "activate_biz_workshop", None)
        if callable(activate):
            activate(True)

    def _toggle_log_console(self, collapsed: bool) -> None:
        self.log_console.setVisible(not collapsed)
        self.btn_clear_log.setVisible(not collapsed)
        self.btn_toggle_log.setText("▴ 展开" if collapsed else "▾ 收起")

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt 接口
        if self._tray_icon is not None:
            self._tray_icon.hide()
        for page in self._pages:
            on_close = getattr(page, "on_close", None)
            if callable(on_close):
                try:
                    on_close()
                except Exception:
                    pass
        super().closeEvent(event)

    def _center_on_screen(self) -> None:
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            return
        frame = self.frameGeometry()
        frame.moveCenter(screen.availableGeometry().center())
        self.move(frame.topLeft())

    # ------------------------------------------------------------------
    # 日志
    # ------------------------------------------------------------------
    def append_log(self, level: str, message: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        color = LOG_COLORS.get(level.upper(), TEXT_MUTED)
        text = escape(str(message)).replace("\n", "<br/>")
        html = (
            f'<span style="color:{TEXT_MUTED}">[{ts}]</span> '
            f'<span style="color:{color};font-weight:600">[{escape(level)}]</span> '
            f'<span style="color:{TEXT}">{text}</span>'
        )
        # 模块构造阶段日志窗口尚未创建，此时仅写入日志文件
        console = getattr(self, "log_console", None)
        if console is not None:
            console.append(html)
            bar = console.verticalScrollBar()
            bar.setValue(bar.maximum())
        try:
            with self._log_file.open("a", encoding="utf-8") as f:
                f.write(f"[{ts}] [{level}] {message}\n")
        except OSError:
            pass
