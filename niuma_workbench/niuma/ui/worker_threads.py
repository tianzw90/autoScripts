"""通用后台工作线程封装与 SQL 语法高亮器。"""

from __future__ import annotations

import re
import traceback
from typing import Any, Callable, Tuple

from PySide6.QtCore import QRegularExpression, QThread, Signal
from PySide6.QtGui import QColor, QFont, QSyntaxHighlighter, QTextCharFormat

from niuma.ui.theme import BLUE_SOFT, GOLD, GREEN, TEXT_MUTED


class WorkerThread(QThread):
    """通用异步任务执行器，将数据库 I/O 与对比计算移至后台线程。"""

    log_signal = Signal(str, str)        # (level, message)
    progress_signal = Signal(int, int)   # (current, total)
    finished_signal = Signal(object)     # 任务返回值
    error_signal = Signal(object)        # 异常对象或 (exc, traceback_str)

    # 应用退出时集中回收，避免 QThread 在运行中被销毁导致进程崩溃。
    _registry: set["WorkerThread"] = set()

    def __init__(
        self,
        fn: Callable[..., Any],
        *args: Any,
        pass_log_cb: bool = False,
        **kwargs: Any,
    ) -> None:
        super().__init__()
        self._fn = fn
        self._args = args
        self._kwargs = kwargs
        self._pass_log_cb = pass_log_cb
        WorkerThread._registry.add(self)

    @classmethod
    def wait_all(cls, timeout_ms: int = 3000) -> None:
        """退出前等待后台线程；超时则终止，避免进程崩溃。"""
        for worker in list(cls._registry):
            try:
                if worker.isRunning():
                    worker.wait(timeout_ms)
                    if worker.isRunning():
                        worker.terminate()
                        worker.wait(1000)
            except RuntimeError:
                pass
            cls._registry.discard(worker)

    def emit_log(self, msg: str, level: str = "INFO") -> None:
        self.log_signal.emit(level, msg)

    def run(self) -> None:
        try:
            if self._pass_log_cb:
                self._kwargs["log_cb"] = lambda m: self.log_signal.emit("INFO", m)
            result = self._fn(*self._args, **self._kwargs)
            self.finished_signal.emit(result)
        except Exception as exc:
            tb = traceback.format_exc()
            self.error_signal.emit((exc, tb))
        finally:
            WorkerThread._registry.discard(self)


class SqlSyntaxHighlighter(QSyntaxHighlighter):
    """轻量级 SQL 语法高亮器（用于实时 SQL 预览框）。"""

    KEYWORDS = [
        "SELECT", "FROM", "WHERE", "AND", "OR", "IN", "IS", "NULL", "NOT",
        "INSERT", "INTO", "VALUES", "UPDATE", "SET", "DELETE",
        "CREATE", "TABLE", "ALTER", "ADD", "COLUMN", "MODIFY", "DROP",
        "PRIMARY", "KEY", "CONSTRAINT", "UNIQUE", "INDEX", "ON",
        "COMMENT", "DEFAULT", "COMMIT", "AS", "TO_TIMESTAMP", "TO_DATE", "CHR",
    ]

    def __init__(self, parent: Any = None) -> None:
        super().__init__(parent)
        self._rules: list[Tuple[QRegularExpression, QTextCharFormat]] = []

        kw_fmt = QTextCharFormat()
        kw_fmt.setForeground(QColor(GOLD))
        kw_fmt.setFontWeight(QFont.Weight.Bold)
        kw_pattern = r"\b(" + "|".join(self.KEYWORDS) + r")\b"
        self._rules.append(
            (
                QRegularExpression(
                    kw_pattern, QRegularExpression.PatternOption.CaseInsensitiveOption
                ),
                kw_fmt,
            )
        )

        str_fmt = QTextCharFormat()
        str_fmt.setForeground(QColor(GREEN))
        self._rules.append((QRegularExpression(r"'([^']|'')*'"), str_fmt))

        num_fmt = QTextCharFormat()
        num_fmt.setForeground(QColor(BLUE_SOFT))
        self._rules.append((QRegularExpression(r"\b\d+(\.\d+)?\b"), num_fmt))

        comment_fmt = QTextCharFormat()
        comment_fmt.setForeground(QColor(TEXT_MUTED))
        comment_fmt.setFontItalic(True)
        self._rules.append((QRegularExpression(r"--[^\n]*"), comment_fmt))

    def highlightBlock(self, text: str) -> None:
        for pattern, fmt in self._rules:
            it = pattern.globalMatch(text)
            while it.hasNext():
                match = it.next()
                self.setFormat(match.capturedStart(), match.capturedLength(), fmt)
