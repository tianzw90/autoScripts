"""业务词典页面：作用域筛选、词条表格与导入导出。"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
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

from niuma.modules.forge.views.common import (
    danger_button,
    error_text,
    make_card,
    muted_label,
    primary_button,
)
from niuma.modules.forge.views.glossary_dialog import (
    GlossaryEditDialog,
    GlossaryExportDialog,
    GlossaryImportDialog,
)
from niuma.ui.theme import BLUE_SOFT


class GlossaryPage(QWidget):
    """业务术语词典管理。"""

    def __init__(self, module: Any, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.module = module
        self._entries: List[Dict[str, Any]] = []
        self._build_ui()
        self.module.current_project_changed.connect(self._on_project_changed)
        self.module.projects_changed.connect(self._on_project_changed)

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(10)

        header = QHBoxLayout()
        header.setSpacing(8)
        title_box = QVBoxLayout()
        title_box.setSpacing(2)
        title = QLabel("业务词典")
        title.setStyleSheet("font-size: 15pt; font-weight: 700;")
        title_box.addWidget(title)
        title_box.addWidget(
            muted_label("维护企业业务术语、口语别名、标准口径与系统代码映射，支撑业务转译时的术语召回")
        )
        header.addLayout(title_box, 1)

        self.cb_scope = QComboBox()
        self.cb_scope.addItem("全部", "all")
        self.cb_scope.addItem("全局词典", "global")
        self.cb_scope.addItem("当前项目词典", "project")
        self.cb_scope.setMinimumWidth(150)
        self.cb_scope.currentIndexChanged.connect(self._on_scope_changed)
        btn_import = QPushButton("导入 JSON")
        btn_import.clicked.connect(self._open_import)
        btn_export = QPushButton("导出 JSON")
        btn_export.clicked.connect(self._open_export)
        btn_add = primary_button("新增词条")
        btn_add.clicked.connect(self._open_create)
        for widget in (self.cb_scope, btn_import, btn_export, btn_add):
            header.addWidget(widget, 0, Qt.AlignmentFlag.AlignBottom)
        outer.addLayout(header)

        card, card_layout = make_card((12, 10, 12, 10), 8)
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(
            ["标准业务术语（含别名）", "口径说明", "系统代码映射", "边界提醒", "作用域", "操作"]
        )
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)
        self.table.setWordWrap(True)
        hv = self.table.horizontalHeader()
        hv.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hv.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        hv.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        hv.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        hv.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        hv.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        card_layout.addWidget(self.table, 1)
        self.lbl_empty = muted_label("暂无词典词条，点击「新增词条」或「导入 JSON」开始维护")
        card_layout.addWidget(self.lbl_empty)
        outer.addWidget(card, 1)
        self._update_scope_enabled()

    # ------------------------------------------------------------------
    def on_show(self) -> None:
        self._update_scope_enabled()
        self.reload()

    def _on_project_changed(self, *_args: Any) -> None:
        self._update_scope_enabled()
        if self._current_scope() == "project":
            if self.module.current_project_id is None:
                self.module.notify("INFO", "尚未选择当前项目，已切换为全局词典")
                with QSignalBlocker(self.cb_scope):
                    self.cb_scope.setCurrentIndex(self.cb_scope.findData("global"))
            self.reload()

    def _update_scope_enabled(self) -> None:
        model = self.cb_scope.model()
        idx = self.cb_scope.findData("project")
        if idx >= 0 and model is not None:
            item = model.item(idx)
            if item is not None:
                item.setEnabled(self.module.current_project_id is not None)
            project = self.module.current_project()
            self.cb_scope.setItemText(
                idx, f"当前项目词典{('（' + project['name'] + '）') if project else ''}"
            )

    def _current_scope(self) -> str:
        return str(self.cb_scope.currentData() or "all")

    def _on_scope_changed(self, _index: int) -> None:
        if self._current_scope() == "project" and self.module.current_project_id is None:
            self.module.notify("INFO", "尚未选择当前项目，已切换为全局词典")
            with QSignalBlocker(self.cb_scope):
                self.cb_scope.setCurrentIndex(self.cb_scope.findData("global"))
        self.reload()

    def reload(self) -> None:
        scope = self._current_scope()
        try:
            if scope == "all":
                entries = self.module.store.list_glossary()
            elif scope == "global":
                entries = self.module.store.list_glossary(None)
            else:
                entries = self.module.store.list_glossary(self.module.current_project_id)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "加载失败", error_text(exc))
            return
        self._entries = entries
        self._fill_table()

    def _scope_label(self, entry: Dict[str, Any]) -> str:
        if entry.get("projectId") is None:
            return "全局"
        project = next((p for p in self.module.projects if p["id"] == entry["projectId"]), None)
        return project["name"] if project else f"项目 #{entry['projectId']}"

    def _fill_table(self) -> None:
        self.table.setRowCount(len(self._entries))
        for row_idx, entry in enumerate(self._entries):
            aliases = entry.get("aliases") or []
            term_text = entry.get("bizTerm", "")
            if aliases:
                term_text += "\n别名：" + "、".join(aliases)
            self.table.setItem(row_idx, 0, QTableWidgetItem(term_text))
            self.table.setItem(row_idx, 1, QTableWidgetItem(entry.get("definition", "")))
            mapping_item = QTableWidgetItem(entry.get("codeMapping") or "—")
            if entry.get("codeMapping"):
                font = mapping_item.font()
                font.setFamily("Consolas")
                mapping_item.setFont(font)
                mapping_item.setForeground(QColor(BLUE_SOFT))
            self.table.setItem(row_idx, 2, mapping_item)
            self.table.setItem(row_idx, 3, QTableWidgetItem(entry.get("boundaryNotes") or "—"))
            self.table.setItem(row_idx, 4, QTableWidgetItem(self._scope_label(entry)))

            ops = QWidget()
            ops_layout = QHBoxLayout(ops)
            ops_layout.setContentsMargins(4, 2, 4, 2)
            ops_layout.setSpacing(4)
            btn_edit = QPushButton("编辑")
            btn_edit.setMinimumWidth(54)
            btn_edit.clicked.connect(lambda _=False, e=entry: self._open_edit(e))
            btn_del = danger_button("删除")
            btn_del.setMinimumWidth(54)
            btn_del.clicked.connect(lambda _=False, e=entry: self._remove_entry(e))
            ops_layout.addWidget(btn_edit)
            ops_layout.addWidget(btn_del)
            self.table.setCellWidget(row_idx, 5, ops)
        self.table.resizeRowsToContents()
        self.lbl_empty.setVisible(not self._entries)

    # ------------------------------------------------------------------
    def _open_create(self) -> None:
        self.module._glossary_prefer_project = self._current_scope() == "project"
        dialog = GlossaryEditDialog(self, self.module, None)
        if dialog.exec() == GlossaryEditDialog.DialogCode.Accepted:
            self.reload()

    def _open_edit(self, entry: Dict[str, Any]) -> None:
        dialog = GlossaryEditDialog(self, self.module, entry)
        if dialog.exec() == GlossaryEditDialog.DialogCode.Accepted:
            self.reload()

    def _remove_entry(self, entry: Dict[str, Any]) -> None:
        answer = QMessageBox.question(
            self,
            "删除确认",
            f"确定删除业务术语「{entry.get('bizTerm', '')}」吗？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            self.module.store.delete_glossary(entry["id"])
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "删除失败", error_text(exc))
            return
        self.module.notify("SUCCESS", "已删除")
        self.reload()

    def _open_import(self) -> None:
        dialog = GlossaryImportDialog(self, self.module)
        if dialog.exec() == GlossaryImportDialog.DialogCode.Accepted:
            self.reload()

    def _open_export(self) -> None:
        scope = self._current_scope()
        try:
            if scope == "all":
                text = self.module.store.export_glossary_text()
            elif scope == "global":
                text = self.module.store.export_glossary_text(None)
            else:
                text = self.module.store.export_glossary_text(self.module.current_project_id or None)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "导出失败", error_text(exc))
            return
        GlossaryExportDialog(self, self.module, text).exec()
