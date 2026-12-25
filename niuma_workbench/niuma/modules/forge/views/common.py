"""提示词工坊视图通用控件与辅助函数。"""

from __future__ import annotations

import difflib
import html
from typing import Any, Callable, Optional, Tuple

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont, QTextOption
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QLabel,
    QLayout,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QTextBrowser,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from niuma.ui.theme import (
    BLUE,
    BLUE_SOFT,
    BORDER,
    GOLD,
    GOLD_HI,
    GREEN,
    RED,
    RED_SOFT,
    SURFACE_ALT,
    TEXT,
    TEXT_MUTED,
    mark_kind,
)
from niuma.ui.worker_threads import WorkerThread

LogFn = Callable[[str, str], None]

# 支持一段文本里简单分行展示
MARKDOWN_CSS = f"""
body {{ color: {TEXT}; background-color: #011433; font-family: "Microsoft YaHei UI", "Segoe UI"; font-size: 10.5pt; }}
h1, h2, h3, h4 {{ color: {GOLD}; }}
h1 {{ font-size: 15pt; }}
h2 {{ font-size: 13pt; }}
h3 {{ font-size: 11.5pt; }}
a {{ color: {BLUE}; }}
code {{ color: {BLUE_SOFT}; background-color: #04295C; }}
pre {{ background-color: #04295C; color: {TEXT}; }}
th {{ background-color: #073B78; color: {GOLD_HI}; }}
td, th {{ border: 1px solid {BORDER}; padding: 4px 8px; }}
table {{ border-collapse: collapse; }}
blockquote {{ color: {TEXT_MUTED}; }}
"""

SEVERITY_KINDS = {"must": "must", "should": "should", "info": "info"}
LEVEL_KINDS = {"error": "must", "warn": "should", "info": "info"}
LEVEL_LABELS = {"error": "错误", "warn": "告警", "info": "提示"}
ISSUE_TYPE_LABELS = {
    "missing_path": "失效路径",
    "budget_exceeded": "预算超限",
    "duplicate_rule": "重复规则",
    "conflict": "语义冲突",
}


def make_card(margins: Tuple[int, int, int, int] = (16, 14, 16, 14), spacing: int = 10) -> Tuple[QFrame, QVBoxLayout]:
    frame = QFrame()
    frame.setObjectName("card")
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(*margins)
    layout.setSpacing(spacing)
    return frame, layout


def section_title(text: str) -> QLabel:
    label = QLabel(text)
    label.setObjectName("sectionTitle")
    return label


def muted_label(text: str = "", wrap: bool = True) -> QLabel:
    label = QLabel(text)
    label.setObjectName("muted")
    label.setWordWrap(wrap)
    return label


def wrap_label(text: str = "", bold: bool = False, color: Optional[str] = None) -> QLabel:
    label = QLabel(text)
    label.setWordWrap(True)
    if bold or color:
        style = []
        if bold:
            style.append("font-weight: 600;")
        if color:
            style.append(f"color: {color};")
        label.setStyleSheet(" ".join(style))
    return label


def primary_button(text: str) -> QPushButton:
    btn = QPushButton(text)
    mark_kind(btn, "primary")
    return btn


def danger_button(text: str) -> QPushButton:
    btn = QPushButton(text)
    mark_kind(btn, "danger")
    return btn


def ghost_button(text: str) -> QPushButton:
    btn = QPushButton(text)
    mark_kind(btn, "ghost")
    return btn


def choice_button(text: str) -> QPushButton:
    btn = QPushButton(text)
    btn.setCheckable(True)
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    mark_kind(btn, "choice")
    return btn


_TAG_PALETTE = {
    "must": (RED_SOFT, "#3A1620", RED),
    "danger": (RED_SOFT, "#3A1620", RED),
    "should": (GOLD_HI, "#3A2E12", GOLD),
    "gold": (GOLD_HI, "#3A2E12", GOLD),
    "info": (BLUE_SOFT, "#0A2A44", BLUE),
    "success": (GREEN, "#0B2E25", GREEN),
    "muted": (TEXT_MUTED, SURFACE_ALT, BORDER),
}


def apply_tag_style(label: QLabel, kind: str = "info") -> None:
    fg, bg, border = _TAG_PALETTE.get(kind, _TAG_PALETTE["info"])
    label.setStyleSheet(
        f"QLabel {{ color: {fg}; background-color: {bg}; border: 1px solid {border};"
        " border-radius: 4px; padding: 1px 7px; font-size: 8.5pt; }"
    )


def tag_label(text: str, kind: str = "info") -> QLabel:
    label = QLabel(text)
    apply_tag_style(label, kind)
    label.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
    return label


class MarkdownView(QTextBrowser):
    """深色主题 Markdown 预览（只读）。"""

    def __init__(self, parent: Optional[QWidget] = None, empty_text: str = "（暂无内容）") -> None:
        super().__init__(parent)
        self.setObjectName("markdownView")
        self.setOpenExternalLinks(False)
        self.setOpenLinks(False)
        self.setReadOnly(True)
        self._empty_text = empty_text
        self.document().setDefaultStyleSheet(MARKDOWN_CSS)

    def set_content(self, text: str, empty_text: Optional[str] = None) -> None:
        content = (text or "").strip()
        if not content:
            self.setPlainText(empty_text or self._empty_text)
            return
        self.setMarkdown(content)


class CodeView(QPlainTextEdit):
    """等宽只读代码 / 文本预览。"""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("sqlPreview")
        self.setReadOnly(True)
        self.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.setWordWrapMode(QTextOption.WrapMode.NoWrap)

    def set_code(self, text: str) -> None:
        self.setPlainText(text or "")


class DiffView(QTextEdit):
    """与磁盘现有内容的 unified diff 着色预览。"""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("codeView")
        self.setReadOnly(True)
        self.setLineWrapMode(QTextEdit.LineWrapMode.NoWrap)
        font = QFont("Consolas")
        font.setStyleHint(QFont.StyleHint.Monospace)
        self.setFont(font)

    def set_diff(self, old_text: Optional[str], new_text: str) -> None:
        old_text = old_text or ""
        new_text = new_text or ""
        if not old_text.strip() and new_text:
            header = f'<div style="color:{GOLD}">【新文件】磁盘上尚无此文件，以下为全部新增内容：</div>'
            body = "".join(
                f'<div style="color:{GREEN}">+ {html.escape(line) if line else "&nbsp;"}</div>'
                for line in new_text.splitlines()
            )
            self.setHtml(header + body)
            return
        diff = list(
            difflib.unified_diff(
                old_text.splitlines(),
                new_text.splitlines(),
                fromfile="磁盘现有",
                tofile="编译产物",
                lineterm="",
                n=3,
            )
        )
        if not diff:
            self.setHtml(f'<div style="color:{TEXT_MUTED}">与磁盘内容完全一致，无需变更。</div>')
            return
        parts = []
        for line in diff:
            escaped = html.escape(line)
            if line.startswith("+++") or line.startswith("---"):
                parts.append(f'<div style="color:{GOLD_HI};font-weight:600">{escaped}</div>')
            elif line.startswith("@@"):
                parts.append(f'<div style="color:{GOLD}">{escaped}</div>')
            elif line.startswith("+"):
                parts.append(f'<div style="color:{GREEN}">{escaped}</div>')
            elif line.startswith("-"):
                parts.append(f'<div style="color:{RED_SOFT}">{escaped}</div>')
            else:
                parts.append(f'<div style="color:{TEXT}">{escaped or "&nbsp;"}</div>')
        self.setHtml("".join(parts))


def clear_layout(layout: QLayout) -> None:
    """清空布局并销毁其中所有控件。"""
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        if widget is not None:
            widget.setParent(None)
            widget.deleteLater()
            continue
        child = item.layout()
        if child is not None:
            clear_layout(child)
            child.deleteLater()


def error_text(exc: BaseException) -> str:
    message = str(exc).strip()
    return message or type(exc).__name__


def copy_to_clipboard(text: str) -> None:
    QApplication.clipboard().setText(text or "")


def run_worker(
    owner: QWidget,
    fn: Callable[[], Any],
    on_success: Callable[[Any], None],
    on_error: Optional[Callable[[BaseException], None]] = None,
) -> WorkerThread:
    """在后台线程执行 fn，结果通过信号回到 UI 线程。"""
    worker = WorkerThread(fn)
    workers = getattr(owner, "_workers", None)
    if workers is None:
        workers = []
        setattr(owner, "_workers", workers)
    workers.append(worker)

    def _finish() -> None:
        if worker in workers:
            workers.remove(worker)

    def _ok(result: Any) -> None:
        _finish()
        try:
            on_success(result)
        except RuntimeError:
            pass

    def _err(err_info: Any) -> None:
        _finish()
        exc = err_info[0] if isinstance(err_info, tuple) else err_info
        try:
            if on_error is not None:
                on_error(exc)
            else:
                QMessageBox.critical(owner, "操作失败", error_text(exc))
        except RuntimeError:
            pass

    worker.finished_signal.connect(_ok)
    worker.error_signal.connect(_err)
    worker.start()
    return worker


def format_iso_time(value: Optional[str]) -> str:
    """2026-12-23T08:00:00.000Z → 2026-12-23 08:00:00（展示用，保持原样截断）。"""
    if not value:
        return ""
    return value.replace("T", " ")[:19]
