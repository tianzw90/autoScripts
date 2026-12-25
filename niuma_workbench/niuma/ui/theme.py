"""全局视觉主题：深海军蓝 + 青色辉光 + 香槟金。

配色参考 `docs/222.png`：深蓝底、青蓝高光、香槟金作为主强调色；
禁用纯黑纯白。
"""

from __future__ import annotations

from pathlib import Path
from string import Template
from typing import Any

from PySide6.QtGui import QColor, QFont, QPalette
from PySide6.QtWidgets import QApplication, QComboBox, QSizePolicy, QWidget

# ---- 色板（参考 docs/222.png：深蓝 + 青辉 + 金） ----
BG = "#021A44"            # 主背景（深海军蓝）
SURFACE = "#04295C"       # 卡片 / 侧边栏
SURFACE_ALT = "#073B78"   # 悬浮 / 输入框
SURFACE_HI = "#0A5AA8"    # 选中 / 激活
FIELD = "#031F4C"         # 输入域
TABLE_BASE = "#011433"    # 表格 / 日志底
ROW_ALT = "#052858"       # 表格交替行
GRID = "#0E3A66"          # 分隔线
GOLD = "#E8C46A"          # 香槟金主强调
GOLD_HI = "#FFF3C4"       # 金色高光
GOLD_DEEP = "#B8862E"     # 金色渐变暗端
GOLD_MID = "#D6A94E"      # 金色渐变中段
BLUE = "#2AE3FC"          # 青蓝辉光
BLUE_SOFT = "#8DE0E4"     # 深色背景上的浅青文字
TEXT = "#EAF8FF"          # 冷白正文
TEXT_MUTED = "#8FB8D9"    # 灰蓝次级文字
BORDER = "#1B4C7E"        # 深蓝边框
BORDER_STRONG = "#2F6C9F"  # 更强蓝边
RED = "#FF6B5A"
RED_SOFT = "#FFB4A8"
GREEN = "#37D6A0"
DISABLED_TEXT = "#587A9E"
DARK_ON_GOLD = "#04122E"

FONT_FAMILY = "Microsoft YaHei UI"
MONO_FAMILY = "Consolas"

# 图标资源目录（QSS 的 url() 需要绝对路径，PyInstaller 打包时通过 build.spec 一并收集）
ASSET_DIR = (Path(__file__).resolve().parent / "assets").as_posix()

_QSS = Template(
    """
* { outline: 0; }

QWidget {
    color: $TEXT;
}

QMainWindow, QDialog { background-color: $BG; }

QWidget#sidebar {
    background-color: $SURFACE;
    border-right: 1px solid $BORDER;
}

QWidget#card, QFrame#card {
    background-color: $SURFACE;
    border: 1px solid $BORDER;
    border-radius: 10px;
}

QFrame#divider {
    background-color: $BORDER;
    border: none;
    max-height: 1px;
    min-height: 1px;
}

QLabel { background: transparent; }
QLabel#brandTitle {
    color: $GOLD_HI;
    font-size: 17pt;
    font-weight: 700;
}
QLabel#brandSubtitle {
    color: $TEXT_MUTED;
    font-size: 9pt;
}
QLabel#sectionTitle {
    color: $GOLD;
    font-weight: 600;
}
QLabel#muted {
    color: $TEXT_MUTED;
}
QLabel#footer {
    color: $TEXT_MUTED;
    font-size: 8.5pt;
}
QLabel#summaryLabel {
    color: $TEXT;
    background-color: $SURFACE_ALT;
    border: 1px solid $BORDER;
    border-radius: 6px;
    padding: 5px 10px;
}

QGroupBox {
    background-color: $SURFACE;
    border: 1px solid $BORDER;
    border-radius: 10px;
    margin-top: 16px;
    padding: 16px 12px 12px 12px;
    font-weight: 600;
}
QGroupBox::title {
    subcontrol-origin: margin;
    subcontrol-position: top left;
    left: 14px;
    padding: 0 6px;
    color: $GOLD;
    background-color: transparent;
}

QPushButton {
    background-color: $SURFACE_ALT;
    color: $TEXT;
    border: 1px solid $BORDER_STRONG;
    border-radius: 7px;
    padding: 6px 14px;
    min-height: 18px;
}
QPushButton:hover {
    background-color: $SURFACE_HI;
    border-color: $GOLD_DEEP;
    color: $GOLD_HI;
}
QPushButton:pressed {
    background-color: $SURFACE_ALT;
    border-color: $GOLD;
}
QPushButton:focus {
    border-color: $BLUE;
}
QPushButton:disabled {
    background-color: $FIELD;
    color: $DISABLED_TEXT;
    border-color: $BORDER;
}
QPushButton[kind="primary"] {
    background-color: qlineargradient(
        x1: 0, y1: 0, x2: 1, y2: 1,
        stop: 0 $GOLD_HI, stop: 0.45 $GOLD_MID, stop: 1 $GOLD_DEEP
    );
    color: $DARK_ON_GOLD;
    border: 1px solid $GOLD_HI;
    font-weight: 700;
    padding: 7px 18px;
}
QPushButton[kind="primary"]:hover {
    background-color: qlineargradient(
        x1: 0, y1: 0, x2: 1, y2: 1,
        stop: 0 $GOLD_HI, stop: 0.55 $GOLD_MID, stop: 1 $GOLD
    );
    border-color: $GOLD_HI;
}
QPushButton[kind="primary"]:pressed {
    background-color: $GOLD_DEEP;
    border-color: $GOLD_MID;
}
QPushButton[kind="primary"]:disabled {
    background-color: $FIELD;
    color: $DISABLED_TEXT;
    border-color: $BORDER;
}
QPushButton[kind="danger"] {
    color: $RED_SOFT;
    background-color: $FIELD;
    border: 1px solid $RED;
}
QPushButton[kind="danger"]:hover {
    color: $TEXT;
    background-color: $SURFACE_ALT;
    border-color: $RED;
}
QPushButton[kind="ghost"] {
    background-color: transparent;
    border: 1px solid transparent;
    color: $TEXT_MUTED;
    padding: 5px 10px;
}
QPushButton[kind="ghost"]:hover {
    background-color: $SURFACE_ALT;
    border-color: $BORDER;
    color: $GOLD_HI;
}

QPushButton:checked {
    background-color: $SURFACE_HI;
    border: 1px solid $GOLD;
    color: $GOLD_HI;
}
QPushButton[kind="choice"] {
    background-color: $FIELD;
    border: 1px solid $BORDER;
    border-radius: 9px;
    padding: 10px 12px;
    text-align: left;
    color: $TEXT;
    font-weight: 400;
}
QPushButton[kind="choice"]:hover {
    border-color: $BORDER_STRONG;
    background-color: $SURFACE_ALT;
}
QPushButton[kind="choice"]:checked {
    background-color: $SURFACE_ALT;
    border: 2px solid $GOLD;
    color: $GOLD_HI;
}
QPushButton#subNavButton {
    background-color: transparent;
    color: $TEXT_MUTED;
    border: 1px solid transparent;
    border-bottom: 2px solid transparent;
    border-radius: 6px;
    padding: 6px 14px;
    font-weight: 600;
}
QPushButton#subNavButton:hover {
    background-color: $SURFACE_ALT;
    color: $TEXT;
}
QPushButton#subNavButton:checked {
    background-color: $SURFACE_ALT;
    color: $GOLD_HI;
    border: 1px solid $BORDER;
    border-bottom: 2px solid $GOLD;
}
QPushButton#segmentButton {
    background-color: $FIELD;
    color: $TEXT_MUTED;
    border: 1px solid $BORDER;
    border-radius: 7px;
    padding: 6px 16px;
    font-weight: 600;
}
QPushButton#segmentButton:hover {
    color: $TEXT;
    border-color: $BORDER_STRONG;
}
QPushButton#segmentButton:checked {
    background-color: $GOLD;
    color: $DARK_ON_GOLD;
    border: 1px solid $GOLD_HI;
    font-weight: 700;
}

QProgressBar {
    background-color: $FIELD;
    border: 1px solid $BORDER;
    border-radius: 6px;
    text-align: center;
    color: $TEXT;
    min-height: 14px;
    max-height: 14px;
}
QProgressBar::chunk {
    background-color: $GOLD;
    border-radius: 5px;
}

QPushButton#navButton {
    background-color: transparent;
    color: $TEXT_MUTED;
    text-align: left;
    padding: 10px 14px;
    border: 1px solid transparent;
    border-left: 3px solid transparent;
    border-radius: 8px;
    font-weight: 600;
    min-height: 22px;
}
QPushButton#navButton:hover {
    background-color: $SURFACE_ALT;
    color: $TEXT;
}
QPushButton#navButton:checked {
    background-color: qlineargradient(
        x1: 0, y1: 0, x2: 1, y2: 0,
        stop: 0 $SURFACE_HI, stop: 1 $SURFACE
    );
    color: $GOLD_HI;
    border: 1px solid $BORDER;
    border-left: 3px solid $GOLD;
}

QToolButton {
    background-color: $SURFACE_ALT;
    color: $TEXT;
    border: 1px solid $BORDER_STRONG;
    border-radius: 6px;
    padding: 3px 8px;
}
QToolButton:hover {
    border-color: $GOLD_DEEP;
    color: $GOLD_HI;
}
QToolButton:checked {
    background-color: $SURFACE_HI;
    color: $GOLD_HI;
    border-color: $GOLD_DEEP;
}

QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QPlainTextEdit, QTextEdit {
    background-color: $FIELD;
    color: $TEXT;
    border: 1px solid $BORDER;
    border-radius: 7px;
    padding: 5px 8px;
    selection-background-color: $GOLD_DEEP;
    selection-color: $DARK_ON_GOLD;
}
QLineEdit:hover, QSpinBox:hover, QDoubleSpinBox:hover, QComboBox:hover,
QPlainTextEdit:hover, QTextEdit:hover {
    border-color: $BORDER_STRONG;
}
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus,
QPlainTextEdit:focus, QTextEdit:focus {
    border-color: $BLUE;
}
QLineEdit:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled, QComboBox:disabled,
QPlainTextEdit:disabled, QTextEdit:disabled {
    background-color: $FIELD;
    color: $DISABLED_TEXT;
    border-color: $BORDER;
}

QComboBox::drop-down {
    subcontrol-origin: padding;
    subcontrol-position: center right;
    border: none;
    width: 26px;
}
QComboBox::down-arrow {
    image: url("$ASSET_DIR/chevron-down.svg");
    width: 12px;
    height: 12px;
    margin-right: 8px;
}
QComboBox QAbstractItemView {
    background-color: $SURFACE;
    color: $TEXT;
    border: 1px solid $BORDER_STRONG;
    selection-background-color: $SURFACE_HI;
    selection-color: $GOLD_HI;
    outline: 0;
}

QSpinBox, QDoubleSpinBox {
    padding-right: 26px;
}
QSpinBox::up-button, QDoubleSpinBox::up-button {
    subcontrol-origin: border;
    subcontrol-position: top right;
    width: 22px;
    border: none;
    border-left: 1px solid $BORDER;
    border-top-right-radius: 7px;
    background-color: transparent;
}
QSpinBox::down-button, QDoubleSpinBox::down-button {
    subcontrol-origin: border;
    subcontrol-position: bottom right;
    width: 22px;
    border: none;
    border-left: 1px solid $BORDER;
    border-bottom-right-radius: 7px;
    background-color: transparent;
}
QSpinBox::up-button:hover, QSpinBox::down-button:hover,
QDoubleSpinBox::up-button:hover, QDoubleSpinBox::down-button:hover {
    background-color: $SURFACE_ALT;
}
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow {
    image: url("$ASSET_DIR/chevron-up.svg");
    width: 9px;
    height: 9px;
}
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {
    image: url("$ASSET_DIR/chevron-down.svg");
    width: 9px;
    height: 9px;
}

QPlainTextEdit#sqlPreview,
QPlainTextEdit#sqlPreviewDialog,
QTextEdit#logConsole {
    font-family: "$MONO_FAMILY";
}
QPlainTextEdit#sqlPreview,
QPlainTextEdit#sqlPreviewDialog {
    background-color: $TABLE_BASE;
    color: $TEXT;
    border: 1px solid $BORDER;
    border-radius: 8px;
    padding: 8px;
    font-size: 10pt;
}
QTextEdit#logConsole {
    background-color: $TABLE_BASE;
    color: $TEXT_MUTED;
    border: 1px solid $BORDER;
    border-radius: 8px;
    padding: 6px 8px;
    font-size: 9pt;
}
QTextBrowser#markdownView {
    background-color: $TABLE_BASE;
    color: $TEXT;
    border: 1px solid $BORDER;
    border-radius: 8px;
    padding: 10px 12px;
}
QTextEdit#codeView {
    background-color: $TABLE_BASE;
    color: $TEXT;
    border: 1px solid $BORDER;
    border-radius: 8px;
    padding: 8px;
    font-family: "$MONO_FAMILY";
    font-size: 9.5pt;
}

QTableWidget, QTableView, QTreeWidget, QTreeView,
QListWidget, QListView {
    background-color: $TABLE_BASE;
    alternate-background-color: $ROW_ALT;
    border: 1px solid $BORDER;
    border-radius: 8px;
    gridline-color: $GRID;
    selection-background-color: $SURFACE_HI;
    selection-color: $GOLD_HI;
    outline: 0;
}
QTableWidget::item, QTreeWidget::item, QListWidget::item {
    padding: 4px 6px;
}
QTableWidget::item:selected, QTreeWidget::item:selected,
QListWidget::item:selected {
    background-color: $SURFACE_HI;
    color: $GOLD_HI;
}
QListWidget::item {
    padding: 7px 8px;
    border-bottom: 1px solid $GRID;
}
QListWidget::item:hover {
    background-color: $SURFACE_ALT;
}
QHeaderView::section {
    background-color: $SURFACE_ALT;
    color: $GOLD;
    border: none;
    border-right: 1px solid $GRID;
    border-bottom: 1px solid $BORDER;
    padding: 6px 8px;
    font-weight: 600;
}
QHeaderView::section:hover {
    background-color: $SURFACE_HI;
}
QTableCornerButton::section {
    background-color: $SURFACE_ALT;
    border: none;
}
QTreeWidget::branch {
    background: transparent;
}

QTabWidget::pane {
    background-color: $SURFACE;
    border: 1px solid $BORDER;
    border-radius: 10px;
    top: -1px;
}
QTabBar::tab {
    background-color: transparent;
    color: $TEXT_MUTED;
    padding: 8px 18px;
    margin-right: 4px;
    border: 1px solid transparent;
    border-top-left-radius: 8px;
    border-top-right-radius: 8px;
    font-weight: 600;
}
QTabBar::tab:hover {
    background-color: $SURFACE_ALT;
    color: $TEXT;
}
QTabBar::tab:selected {
    background-color: $SURFACE;
    color: $GOLD_HI;
    border: 1px solid $BORDER;
    border-bottom-color: $SURFACE;
}

QCheckBox, QRadioButton {
    spacing: 8px;
    background: transparent;
}
QCheckBox::indicator, QRadioButton::indicator {
    width: 15px;
    height: 15px;
    background-color: $FIELD;
    border: 1px solid $BORDER_STRONG;
}
QCheckBox::indicator {
    border-radius: 4px;
}
QRadioButton::indicator {
    border-radius: 8px;
}
QCheckBox::indicator:hover, QRadioButton::indicator:hover {
    border-color: $GOLD;
}
QCheckBox::indicator:checked {
    background-color: $GOLD;
    border-color: $GOLD_HI;
    image: url("$ASSET_DIR/check-dark.svg");
}
QRadioButton::indicator:checked {
    background-color: $GOLD;
    border: 4px solid $FIELD;
}
QCheckBox#chkDanger:checked {
    color: $RED_SOFT;
}

QSplitter::handle {
    background-color: transparent;
}
QSplitter::handle:horizontal { width: 8px; }
QSplitter::handle:vertical { height: 8px; }
QSplitter::handle:hover {
    background-color: $SURFACE_ALT;
    border-radius: 3px;
}

QScrollArea {
    background: transparent;
    border: none;
}
QScrollArea > QWidget > QWidget {
    background: transparent;
}

QScrollBar:vertical {
    background: transparent;
    width: 10px;
    margin: 2px 2px 2px 0;
}
QScrollBar::handle:vertical {
    background: $BORDER_STRONG;
    min-height: 30px;
    border-radius: 4px;
}
QScrollBar::handle:vertical:hover { background: $BLUE; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }

QScrollBar:horizontal {
    background: transparent;
    height: 10px;
    margin: 0 2px 2px 2px;
}
QScrollBar::handle:horizontal {
    background: $BORDER_STRONG;
    min-width: 30px;
    border-radius: 4px;
}
QScrollBar::handle:horizontal:hover { background: $BLUE; }
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width: 0; }
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal { background: transparent; }

QStatusBar {
    background-color: $SURFACE;
    color: $TEXT_MUTED;
    border-top: 1px solid $BORDER;
}
QStatusBar::item { border: none; }
QStatusBar QLabel {
    color: $TEXT_MUTED;
    padding: 0 8px;
}

QMenu {
    background-color: $SURFACE;
    color: $TEXT;
    border: 1px solid $BORDER_STRONG;
    padding: 4px;
}
QMenu::item {
    padding: 6px 28px 6px 12px;
    border-radius: 4px;
}
QMenu::item:selected {
    background-color: $SURFACE_HI;
    color: $GOLD_HI;
}
QMenu::item:disabled {
    color: $DISABLED_TEXT;
}
QMenu::separator {
    height: 1px;
    background: $BORDER;
    margin: 4px 8px;
}

QToolTip {
    color: $TEXT;
    background-color: $SURFACE_ALT;
    border: 1px solid $BORDER_STRONG;
    padding: 5px 8px;
}
"""
)

STYLESHEET = _QSS.substitute(
    BG=BG,
    SURFACE=SURFACE,
    SURFACE_ALT=SURFACE_ALT,
    SURFACE_HI=SURFACE_HI,
    FIELD=FIELD,
    TABLE_BASE=TABLE_BASE,
    ROW_ALT=ROW_ALT,
    GRID=GRID,
    GOLD=GOLD,
    GOLD_HI=GOLD_HI,
    GOLD_DEEP=GOLD_DEEP,
    GOLD_MID=GOLD_MID,
    BLUE=BLUE,
    BLUE_SOFT=BLUE_SOFT,
    TEXT=TEXT,
    TEXT_MUTED=TEXT_MUTED,
    BORDER=BORDER,
    BORDER_STRONG=BORDER_STRONG,
    RED=RED,
    RED_SOFT=RED_SOFT,
    DISABLED_TEXT=DISABLED_TEXT,
    DARK_ON_GOLD=DARK_ON_GOLD,
    FONT_FAMILY=FONT_FAMILY,
    MONO_FAMILY=MONO_FAMILY,
    ASSET_DIR=ASSET_DIR,
)


def apply_theme(app: QApplication) -> None:
    """应用 Fusion 风格、深色调色板与全局 QSS。"""
    app.setStyle("Fusion")

    font = QFont()
    font.setFamilies([FONT_FAMILY, "Segoe UI", "Arial"])
    font.setPointSize(9)
    app.setFont(font)

    palette = QPalette()
    palette.setColor(QPalette.ColorRole.Window, QColor(BG))
    palette.setColor(QPalette.ColorRole.WindowText, QColor(TEXT))
    palette.setColor(QPalette.ColorRole.Base, QColor(TABLE_BASE))
    palette.setColor(QPalette.ColorRole.AlternateBase, QColor(SURFACE))
    palette.setColor(QPalette.ColorRole.ToolTipBase, QColor(SURFACE_ALT))
    palette.setColor(QPalette.ColorRole.ToolTipText, QColor(TEXT))
    palette.setColor(QPalette.ColorRole.Text, QColor(TEXT))
    palette.setColor(QPalette.ColorRole.PlaceholderText, QColor(TEXT_MUTED))
    palette.setColor(QPalette.ColorRole.Button, QColor(SURFACE_ALT))
    palette.setColor(QPalette.ColorRole.ButtonText, QColor(TEXT))
    palette.setColor(QPalette.ColorRole.BrightText, QColor(GOLD_HI))
    palette.setColor(QPalette.ColorRole.Link, QColor(BLUE))
    palette.setColor(QPalette.ColorRole.Highlight, QColor(SURFACE_HI))
    palette.setColor(QPalette.ColorRole.HighlightedText, QColor(GOLD_HI))
    for role in (
        QPalette.ColorRole.WindowText,
        QPalette.ColorRole.Text,
        QPalette.ColorRole.ButtonText,
    ):
        palette.setColor(QPalette.ColorGroup.Disabled, role, QColor(DISABLED_TEXT))
    palette.setColor(
        QPalette.ColorGroup.Disabled,
        QPalette.ColorRole.Base,
        QColor(FIELD),
    )
    app.setPalette(palette)
    app.setStyleSheet(STYLESHEET)


def mark_kind(widget: QWidget, kind: str) -> None:
    """为按钮设置语义类型（primary / danger / ghost），供 QSS 选择。"""
    widget.setProperty("kind", kind)
    style: Any = widget.style()
    style.unpolish(widget)
    style.polish(widget)


def polish_combo(combo: QComboBox, min_chars: int = 10) -> None:
    """让下拉框按固定字符宽度计算最小尺寸，长文本时可随窗口收缩。"""
    combo.setSizeAdjustPolicy(
        QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
    )
    combo.setMinimumContentsLength(min_chars)
    combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
