"""历史规范单：列表、详情、口令导出与删除。"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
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

from niuma.modules.forge.constants import SCENARIO_LABELS, STATUS_LABELS
from niuma.modules.forge.views.common import (
    danger_button,
    error_text,
    make_card,
    muted_label,
    primary_button,
    section_title,
)
from niuma.modules.forge.views.spec_detail_dialog import SpecDetailDialog, TokenDialog
from niuma.ui.theme import GOLD, GREEN, TEXT_MUTED


class BizHistoryPage(QWidget):
    """历史业务规范单列表。"""

    def __init__(self, module: Any, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.module = module
        self._rows: List[Dict[str, Any]] = []
        self._build_ui()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(10)

        header = QHBoxLayout()
        header.setSpacing(8)
        title_box = QVBoxLayout()
        title_box.setSpacing(2)
        title = QLabel("历史规范单")
        title.setStyleSheet("font-size: 15pt; font-weight: 700;")
        title_box.addWidget(title)
        title_box.addWidget(muted_label("查看已生成的业务规范单，支持复制提示词、导出口令与删除"))
        header.addLayout(title_box, 1)
        btn_refresh = QPushButton("刷新")
        btn_refresh.clicked.connect(self.reload)
        btn_new = primary_button("新建转译")
        btn_new.clicked.connect(lambda: self.module.show_page("biz_workshop"))
        header.addWidget(btn_refresh, 0, Qt.AlignmentFlag.AlignBottom)
        header.addWidget(btn_new, 0, Qt.AlignmentFlag.AlignBottom)
        outer.addLayout(header)

        card, card_layout = make_card((12, 10, 12, 10), 8)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["单号", "标题", "场景", "状态", "更新时间"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)
        header_view = self.table.horizontalHeader()
        header_view.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header_view.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header_view.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header_view.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        header_view.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        self.table.itemSelectionChanged.connect(self._update_actions)
        self.table.cellDoubleClicked.connect(lambda _r, _c: self._open_detail())
        card_layout.addWidget(self.table, 1)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.btn_view = QPushButton("查看详情")
        self.btn_view.clicked.connect(self._open_detail)
        self.btn_token = QPushButton("导出口令")
        self.btn_token.clicked.connect(self._show_token)
        self.btn_delete = danger_button("删除")
        self.btn_delete.clicked.connect(self._remove_selected)
        actions.addWidget(self.btn_view)
        actions.addWidget(self.btn_token)
        actions.addWidget(self.btn_delete)
        actions.addSpacing(10)
        self.lbl_empty = muted_label("暂无业务规范单，去「转译工坊」创建第一条吧")
        actions.addWidget(self.lbl_empty)
        actions.addStretch(1)
        card_layout.addLayout(actions)
        outer.addWidget(card, 1)
        self._update_actions()

    # ------------------------------------------------------------------
    def on_show(self) -> None:
        self.reload()

    def reload(self) -> None:
        try:
            self._rows = self.module.store.list_spec_summaries()
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "加载失败", error_text(exc))
            return
        self.table.setRowCount(len(self._rows))
        for row_idx, row in enumerate(self._rows):
            spec_no_item = QTableWidgetItem(row["specNo"])
            spec_no_item.setData(Qt.ItemDataRole.UserRole, row["id"])
            font = spec_no_item.font()
            font.setFamily("Consolas")
            spec_no_item.setFont(font)
            self.table.setItem(row_idx, 0, spec_no_item)
            self.table.setItem(row_idx, 1, QTableWidgetItem(row["title"]))
            self.table.setItem(
                row_idx, 2, QTableWidgetItem(SCENARIO_LABELS.get(row["scenario"], row["scenario"]))
            )
            status_item = QTableWidgetItem(STATUS_LABELS.get(row["status"], row["status"]))
            color = {"confirmed": GREEN, "clarified": GOLD}.get(row["status"], TEXT_MUTED)
            status_item.setForeground(QColor(color))
            self.table.setItem(row_idx, 3, status_item)
            self.table.setItem(row_idx, 4, QTableWidgetItem(row.get("updatedAt") or ""))
        self.table.resizeColumnsToContents()
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.lbl_empty.setVisible(not self._rows)
        self._update_actions()

    def _selected_row(self) -> Optional[Dict[str, Any]]:
        row_idx = self.table.currentRow()
        if row_idx < 0 or row_idx >= len(self._rows):
            return None
        return self._rows[row_idx]

    def _update_actions(self) -> None:
        has_selection = self._selected_row() is not None
        for btn in (self.btn_view, self.btn_token, self.btn_delete):
            btn.setEnabled(has_selection)

    def _open_detail(self) -> None:
        row = self._selected_row()
        if row is None:
            return
        spec = self.module.store.get_spec(row["id"])
        if spec is None:
            QMessageBox.warning(self, "提示", "业务规范单不存在")
            self.reload()
            return
        dialog = SpecDetailDialog(self, self.module, spec)
        dialog.exec()
        if dialog.go_assembler_requested:
            self.module.show_page("task_assembler")
            page = self.module.page("task_assembler")
            if page is not None:
                page.select_spec(spec["id"])

    def _show_token(self) -> None:
        row = self._selected_row()
        if row is None:
            return
        try:
            token = self.module.engine.export_token(row["id"])
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "导出失败", error_text(exc))
            return
        TokenDialog(self, self.module, f"{row['specNo']} 交接口令", token).exec()

    def _remove_selected(self) -> None:
        row = self._selected_row()
        if row is None:
            return
        answer = QMessageBox.question(
            self,
            "删除确认",
            f"确定删除业务规范单「{row['specNo']}」吗？删除后不可恢复。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            self.module.store.delete_spec(row["id"])
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "删除失败", error_text(exc))
            return
        self.module.notify("SUCCESS", "已删除")
        self.reload()
