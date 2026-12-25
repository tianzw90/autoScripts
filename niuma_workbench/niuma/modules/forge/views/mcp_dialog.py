"""内置 MCP Server 配置指引对话框。"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from niuma.modules.forge.views.common import (
    CodeView,
    copy_to_clipboard,
    make_card,
    muted_label,
    tag_label,
    wrap_label,
)


class McpConfigDialog(QDialog):
    """展示 MCP 端点、运行状态与各客户端配置片段（可一键复制）。"""

    def __init__(self, parent: QWidget, module: Any) -> None:
        super().__init__(parent)
        self.module = module
        self.setWindowTitle("内置 MCP Server 配置指引")
        self.resize(760, 680)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 16, 18, 16)
        outer.setSpacing(10)

        status = module.mcp_status
        endpoint_card, endpoint_layout = make_card((14, 12, 14, 12), 6)
        row = QHBoxLayout()
        left = QVBoxLayout()
        left.setSpacing(2)
        left.addWidget(wrap_label("服务端点（仅本机 127.0.0.1 可访问）", bold=True))
        endpoint_label = QLabel(status.get("endpoint", ""))
        endpoint_label.setStyleSheet("font-family: Consolas; font-size: 9.5pt;")
        endpoint_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        left.addWidget(endpoint_label)
        row.addLayout(left, 1)
        running = bool(status.get("running"))
        row.addWidget(tag_label("运行中" if running else "未运行", "success" if running else "danger"))
        endpoint_layout.addLayout(row)
        if status.get("error"):
            endpoint_layout.addWidget(wrap_label(str(status["error"]), color="#FF6B5A"))
        outer.addWidget(endpoint_card)

        outer.addWidget(
            muted_label(
                "客户端启动时自动在 127.0.0.1 启动本地 MCP 服务，暴露 list_projects / pull_biz_spec / "
                "assemble_dev_prompt / get_module_rules / record_coding_lesson 五个工具。"
                "将下方配置粘贴到对应的 AI 编码工具即可接入。"
            )
        )

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        host = QWidget()
        host_layout = QVBoxLayout(host)
        host_layout.setContentsMargins(0, 0, 0, 0)
        host_layout.setSpacing(10)
        snippets = status.get("configSnippets") or {}
        for label, snippet in snippets.items():
            card, card_layout = make_card((12, 10, 12, 10), 8)
            header = QHBoxLayout()
            header.addWidget(wrap_label(str(label), bold=True))
            header.addStretch(1)
            btn_copy = QPushButton("复制")
            btn_copy.clicked.connect(lambda _=False, text=snippet: self._copy(text))
            header.addWidget(btn_copy)
            card_layout.addLayout(header)
            code = CodeView()
            code.set_code(snippet)
            code.setFixedHeight(min(150, 36 + 20 * max(1, len(snippet.splitlines()))))
            card_layout.addWidget(code)
            host_layout.addWidget(card)
        host_layout.addStretch(1)
        scroll.setWidget(host)
        outer.addWidget(scroll, 1)

        close_row = QHBoxLayout()
        close_row.addStretch(1)
        btn_close = QPushButton("关闭")
        btn_close.clicked.connect(self.accept)
        close_row.addWidget(btn_close)
        outer.addLayout(close_row)

    def _copy(self, text: str) -> None:
        copy_to_clipboard(text)
        self.module.notify("SUCCESS", "已复制到剪贴板")
