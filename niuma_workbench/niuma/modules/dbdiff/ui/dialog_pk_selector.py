"""弹窗：当待对比表无物理主键时，引导用户勾选临时联合唯一键。"""

from __future__ import annotations

from typing import List

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QVBoxLayout,
)

from niuma.ui.theme import mark_kind


class PrimaryKeySelectorDialog(QDialog):
    """无主键表的临时联合唯一键选择弹窗。"""

    def __init__(
        self,
        table_name: str,
        columns: List[str],
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"指定临时唯一键 - {table_name}")
        self.resize(420, 460)
        self._selected_columns: List[str] = []

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 14)
        layout.setSpacing(10)
        tip = QLabel(
            f"表 <b>{table_name}</b> 未定义物理主键。\n"
            "请勾选 1 个或多个字段作为临时联合唯一键，以执行行级数据对比："
        )
        tip.setWordWrap(True)
        layout.addWidget(tip)

        self.list_widget = QListWidget()
        for col in columns:
            item = QListWidgetItem(col)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Unchecked)
            self.list_widget.addItem(item)
        layout.addWidget(self.list_widget, 1)

        hint = QLabel("该选择仅用于本次对比，不会写入数据库结构。")
        hint.setObjectName("muted")
        layout.addWidget(hint)

        btn_box = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        ok_btn = btn_box.button(QDialogButtonBox.StandardButton.Ok)
        if ok_btn is not None:
            ok_btn.setText("确定")
            mark_kind(ok_btn, "primary")
        cancel_btn = btn_box.button(QDialogButtonBox.StandardButton.Cancel)
        if cancel_btn is not None:
            cancel_btn.setText("取消")
        btn_box.accepted.connect(self._on_accept)
        btn_box.rejected.connect(self.reject)
        layout.addWidget(btn_box)

    def _on_accept(self) -> None:
        selected: List[str] = []
        for i in range(self.list_widget.count()):
            item = self.list_widget.item(i)
            if item.checkState() == Qt.CheckState.Checked:
                selected.append(item.text())
        if not selected:
            QMessageBox.warning(self, "提示", "请至少勾选一个字段作为临时唯一键。")
            return
        self._selected_columns = selected
        self.accept()

    def selected_columns(self) -> List[str]:
        return self._selected_columns
