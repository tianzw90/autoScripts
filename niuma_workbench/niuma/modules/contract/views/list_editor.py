"""列表编辑器：表格 + 新增/编辑/复制/删除/上移/下移 + 行编辑对话框。"""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional, Tuple

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from niuma.modules.contract.constants import LABELS
from niuma.modules.contract.services.data import deep_copy, gen_id19
from niuma.modules.contract.views.object_form import ObjectForm
from niuma.ui.theme import ROW_ALT, mark_kind


class ListEditor(QWidget):
    """列表编辑器，行数据在对话框内用 ObjectForm 编辑。"""

    def __init__(
        self,
        rows: List[Dict[str, Any]],
        display_columns: List[Tuple[str, str, int]],
        choices: Optional[Dict[str, List[Tuple[str, str]]]] = None,
        keys: Optional[List[str]] = None,
        label_overrides: Optional[Dict[str, str]] = None,
        title: str = "",
        display_maps: Optional[Dict[str, Dict[str, Any]]] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.rows: List[Dict[str, Any]] = [deep_copy(row) for row in rows]
        self.display_columns = display_columns
        self.choices = choices or {}
        self.label_overrides = label_overrides or {}
        self.display_maps = display_maps or {}
        self.keys = list(keys) if keys else self._collect_keys()
        self._custom_buttons: List[QPushButton] = []

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        toolbar = QHBoxLayout()
        toolbar.setSpacing(6)
        if title:
            label = QLabel(title)
            label.setStyleSheet("font-weight: 700; font-size: 11pt;")
            toolbar.addWidget(label)
            toolbar.addSpacing(6)

        for text, callback in (
            ("新增", self._add),
            ("编辑", self._edit),
            ("复制", self._copy),
            ("删除", self._delete),
            ("上移", lambda: self._move(-1)),
            ("下移", lambda: self._move(1)),
        ):
            button = QPushButton(text)
            if text == "删除":
                mark_kind(button, "danger")
            elif text in ("复制", "上移", "下移"):
                mark_kind(button, "ghost")
            button.clicked.connect(callback)
            toolbar.addWidget(button)
        self._toolbar = toolbar
        toolbar.addStretch(1)
        self.lbl_summary = QLabel("")
        self.lbl_summary.setObjectName("muted")
        toolbar.addWidget(self.lbl_summary)
        layout.addLayout(toolbar)

        self.table = QTableWidget(0, len(display_columns))
        self.table.setHorizontalHeaderLabels(
            [label for _key, label, _width in display_columns]
        )
        self.table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.table.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection
        )
        self.table.setEditTriggers(
            QAbstractItemView.EditTrigger.NoEditTriggers
        )
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(28)
        header = self.table.horizontalHeader()
        for index, (_key, _label, width) in enumerate(display_columns):
            header.setSectionResizeMode(index, QHeaderView.ResizeMode.Interactive)
            self.table.setColumnWidth(index, width)
        header.setStretchLastSection(True)
        self.table.cellDoubleClicked.connect(lambda _r, _c: self._edit())
        layout.addWidget(self.table, 1)

        self._refresh()

    # ------------------------------------------------------------------
    def _collect_keys(self) -> List[str]:
        keys: List[str] = []
        for row in self.rows:
            for key in row.keys():
                if key not in keys:
                    keys.append(key)
        return keys

    def _label(self, key: str) -> str:
        return self.label_overrides.get(key, LABELS.get(key, key))

    def add_button(self, text: str, callback: Callable[[], None]) -> QPushButton:
        button = QPushButton(text)
        button.clicked.connect(callback)
        # 插到 summary 之前
        index = self._toolbar.count() - 2
        self._toolbar.insertWidget(index, button)
        self._custom_buttons.append(button)
        return button

    def _refresh(self) -> None:
        self.table.setRowCount(0)
        for row_index, row in enumerate(self.rows):
            self.table.insertRow(row_index)
            for col, (key, _label, _width) in enumerate(self.display_columns):
                value = row.get(key, "")
                if key in self.display_maps and value is not None:
                    value = self.display_maps[key].get(str(value), value)
                item = QTableWidgetItem("" if value is None else str(value))
                if row_index % 2:
                    item.setBackground(QColor(ROW_ALT))
                self.table.setItem(row_index, col, item)
        self.lbl_summary.setText(f"共 {len(self.rows)} 条")

    def _selected_index(self) -> Optional[int]:
        row = self.table.currentRow()
        return row if row >= 0 else None

    def _new_row(self) -> Dict[str, Any]:
        if self.rows:
            row = deep_copy(self.rows[0])
        else:
            row = {key: "" for key in self.keys}
        for key in list(row.keys()):
            if key in (
                "id",
                "contractId",
                "frameContId",
                "contractSignId",
                "contractTargetId",
                "contractApplicableCompanyId",
            ):
                row[key] = ""
        if "id" in self.keys:
            row["id"] = gen_id19()
        return row

    def _dialog(self, row: Dict[str, Any], title: str) -> Optional[Dict[str, Any]]:
        dialog = QDialog(self)
        dialog.setWindowTitle(title)
        dialog.resize(1000, 740)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)

        form = ObjectForm(
            row,
            choices=self.choices,
            label_overrides=self.label_overrides,
            parent=dialog,
        )
        layout.addWidget(form, 1)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        btn_cancel = QPushButton("取消")
        btn_ok = QPushButton("确定")
        mark_kind(btn_ok, "primary")
        buttons.addWidget(btn_cancel)
        buttons.addWidget(btn_ok)
        layout.addLayout(buttons)

        result: Dict[str, Any] = {"ok": False, "data": None}

        def accept() -> None:
            try:
                data = form.get_data()
            except ValueError as exc:
                QMessageBox.warning(dialog, "输入错误", str(exc))
                return
            result["ok"] = True
            result["data"] = data
            dialog.accept()

        btn_cancel.clicked.connect(dialog.reject)
        btn_ok.clicked.connect(accept)
        dialog.exec()
        return result["data"] if result["ok"] else None

    # ------------------------------------------------------------------
    def _add(self) -> None:
        row = self._new_row()
        data = self._dialog(row, "新增")
        if data is not None:
            self.rows.append(data)
            self._refresh()

    def _edit(self) -> None:
        index = self._selected_index()
        if index is None:
            QMessageBox.information(self, "提示", "请先选择一行")
            return
        data = self._dialog(deep_copy(self.rows[index]), "编辑")
        if data is not None:
            self.rows[index] = data
            self._refresh()

    def _copy(self) -> None:
        index = self._selected_index()
        if index is None:
            QMessageBox.information(self, "提示", "请先选择一行")
            return
        row = deep_copy(self.rows[index])
        if "id" in row:
            row["id"] = gen_id19()
        self.rows.insert(index + 1, row)
        self._refresh()

    def _delete(self) -> None:
        index = self._selected_index()
        if index is None:
            QMessageBox.information(self, "提示", "请先选择一行")
            return
        answer = QMessageBox.question(
            self,
            "确认",
            "确定删除选中的这一行？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer == QMessageBox.StandardButton.Yes:
            del self.rows[index]
            self._refresh()

    def _move(self, delta: int) -> None:
        index = self._selected_index()
        if index is None:
            QMessageBox.information(self, "提示", "请先选择一行")
            return
        new_index = index + delta
        if new_index < 0 or new_index >= len(self.rows):
            return
        self.rows[index], self.rows[new_index] = (
            self.rows[new_index],
            self.rows[index],
        )
        self._refresh()
        self.table.setCurrentCell(new_index, 0)

    def add_template_row(
        self, overrides: Dict[str, Any], title: str = "新增"
    ) -> None:
        row = self._new_row()
        row.update(deep_copy(overrides))
        if "indexSort" in row:
            row["indexSort"] = len(self.rows)
        data = self._dialog(row, title)
        if data is not None:
            self.rows.append(data)
            self._refresh()

    def get_rows(self) -> List[Dict[str, Any]]:
        return deep_copy(self.rows)

    def set_rows(self, rows: List[Dict[str, Any]]) -> None:
        self.rows = [deep_copy(row) for row in rows]
        if not self.keys:
            self.keys = self._collect_keys()
        self._refresh()
