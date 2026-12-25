"""SQL 占位符填充对话框：填写 {{变量}} 并预览替换后的 SQL。"""

from __future__ import annotations

from typing import Dict, List, Optional, Sequence

from PySide6.QtWidgets import (
    QDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from niuma.modules.sqlbook.store import render_sql
from niuma.ui.theme import TEXT_MUTED, mark_kind
from niuma.ui.worker_threads import SqlSyntaxHighlighter


class PlaceholderDialog(QDialog):
    """收集 {{变量}} 的取值；留空的变量保持原占位符不变。"""

    def __init__(
        self,
        sql: str,
        names: Sequence[str],
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._sql = sql
        self._names = list(names)
        self._edits: Dict[str, QLineEdit] = {}

        self.setWindowTitle("填充 SQL 变量")
        self.resize(680, 460)
        self._build_ui()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)

        hint = QLabel(
            "SQL 中包含以下变量，填写后将替换到复制的 SQL 中；留空的变量保持原样。"
        )
        hint.setStyleSheet(f"color: {TEXT_MUTED};")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        form_host = QWidget()
        grid = QGridLayout(form_host)
        grid.setContentsMargins(0, 0, 8, 0)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(8)
        for row, name in enumerate(self._names):
            label = QLabel(f"{{{{{name}}}}}")
            label.setStyleSheet("font-weight: 600;")
            edit = QLineEdit()
            edit.setPlaceholderText(f"输入 {name} 的值")
            edit.textChanged.connect(self._update_preview)
            self._edits[name] = edit
            grid.addWidget(label, row, 0)
            grid.addWidget(edit, row, 1)
        grid.setColumnStretch(1, 1)
        if self._names:
            form_host.setMinimumHeight(len(self._names) * 36)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setMaximumHeight(180)
        scroll.setWidget(form_host)
        layout.addWidget(scroll)

        preview_label = QLabel("替换预览")
        preview_label.setStyleSheet("font-weight: 600;")
        layout.addWidget(preview_label)
        self.preview = QPlainTextEdit()
        self.preview.setObjectName("sqlPreviewDialog")
        self.preview.setReadOnly(True)
        self.preview.setMinimumHeight(140)
        SqlSyntaxHighlighter(self.preview.document())
        layout.addWidget(self.preview, 1)

        buttons = QHBoxLayout()
        buttons.addStretch()
        self.btn_cancel = QPushButton("取消")
        self.btn_cancel.clicked.connect(self.reject)
        self.btn_ok = QPushButton("确定复制")
        mark_kind(self.btn_ok, "primary")
        self.btn_ok.setDefault(True)
        self.btn_ok.clicked.connect(self.accept)
        buttons.addWidget(self.btn_cancel)
        buttons.addWidget(self.btn_ok)
        layout.addLayout(buttons)

        self._update_preview()

    def values(self) -> Dict[str, str]:
        return {
            name: edit.text().strip() for name, edit in self._edits.items()
        }

    def rendered_sql(self) -> str:
        return render_sql(self._sql, self.values())

    def _update_preview(self) -> None:
        self.preview.setPlainText(self.rendered_sql())
