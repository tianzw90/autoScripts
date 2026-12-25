"""业务规范单详情 / 交接口令对话框。"""

from __future__ import annotations

import json
from typing import Any, Dict

from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QPlainTextEdit,
    QPushButton,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from niuma.modules.forge.constants import SCENARIO_LABELS, STATUS_LABELS
from niuma.modules.forge.views.common import (
    CodeView,
    MarkdownView,
    copy_to_clipboard,
    muted_label,
    primary_button,
    tag_label,
)


class TokenDialog(QDialog):
    """展示单行交接口令（CFSPEC1:...）。"""

    def __init__(self, parent: QWidget, module: Any, title: str, token: str) -> None:
        super().__init__(parent)
        self.module = module
        self.setWindowTitle(title)
        self.resize(700, 260)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 16, 18, 16)
        outer.setSpacing(10)
        self.ed_token = QPlainTextEdit()
        self.ed_token.setReadOnly(True)
        self.ed_token.setPlainText(token)
        outer.addWidget(self.ed_token, 1)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        btn_close = QPushButton("关闭")
        btn_close.clicked.connect(self.accept)
        btn_copy = primary_button("复制口令")
        btn_copy.clicked.connect(self._copy)
        buttons.addWidget(btn_close)
        buttons.addWidget(btn_copy)
        outer.addLayout(buttons)

    def _copy(self) -> None:
        copy_to_clipboard(self.ed_token.toPlainText())
        self.module.notify("SUCCESS", "已复制到剪贴板")


class SpecDetailDialog(QDialog):
    """规范单详情：确认清单 / 专业提示词 / Delta Spec / 研发提示词。"""

    def __init__(self, parent: QWidget, module: Any, spec: Dict[str, Any]) -> None:
        super().__init__(parent)
        self.module = module
        self.spec = spec
        self.go_assembler_requested = False
        self.setWindowTitle(f"{spec.get('specNo', '')} · {spec.get('title', '')}")
        self.resize(940, 700)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 16, 18, 16)
        outer.setSpacing(10)

        header = QHBoxLayout()
        header.setSpacing(8)
        header.addWidget(tag_label(STATUS_LABELS.get(spec.get("status", ""), spec.get("status", "")), "success" if spec.get("status") == "confirmed" else "should"))
        header.addWidget(tag_label(SCENARIO_LABELS.get(spec.get("scenario", ""), spec.get("scenario", "")), "info"))
        header.addWidget(muted_label(f"更新时间：{spec.get('updatedAt', '')}", wrap=False))
        header.addStretch(1)
        btn_copy_biz = QPushButton("复制专业提示词")
        btn_copy_biz.clicked.connect(lambda: self._copy(spec.get("bizPromptMd", "")))
        header.addWidget(btn_copy_biz)
        if spec.get("devPromptMd"):
            btn_copy_dev = QPushButton("复制研发提示词")
            btn_copy_dev.clicked.connect(lambda: self._copy(spec.get("devPromptMd", "")))
            header.addWidget(btn_copy_dev)
        if spec.get("status") == "confirmed":
            self.btn_assembler = primary_button("去任务装配台")
            self.btn_assembler.clicked.connect(self._go_assembler)
            header.addWidget(self.btn_assembler)
        outer.addLayout(header)

        tabs = QTabWidget()
        checklist = MarkdownView()
        checklist.set_content(spec.get("bizChecklistMd", ""))
        tabs.addTab(checklist, "业务确认清单")
        prompt = MarkdownView()
        prompt.set_content(spec.get("bizPromptMd", ""))
        tabs.addTab(prompt, "专业提示词")
        delta = CodeView()
        delta.set_code(json.dumps(spec.get("deltaSpec") or {}, ensure_ascii=False, indent=2))
        tabs.addTab(delta, "Delta Spec")
        dev = MarkdownView()
        dev.set_content(
            spec.get("devPromptMd", ""),
            "尚未装配研发执行提示词，可在「任务装配台」中装配",
        )
        tabs.addTab(dev, "研发提示词")
        outer.addWidget(tabs, 1)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        btn_close = QPushButton("关闭")
        btn_close.clicked.connect(self.accept)
        buttons.addWidget(btn_close)
        outer.addLayout(buttons)

    def _copy(self, text: str) -> None:
        if not text:
            return
        copy_to_clipboard(text)
        self.module.notify("SUCCESS", "已复制到剪贴板")

    def _go_assembler(self) -> None:
        self.go_assembler_requested = True
        self.accept()
