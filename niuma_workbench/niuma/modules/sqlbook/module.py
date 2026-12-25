"""常用 SQL 管理模块：分类收藏、搜索、一键复制常见 SQL 与导入导出。"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtGui import QFontMetricsF, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from niuma.modules.sqlbook.store import (
    ALL_CATEGORY,
    UNCATEGORIZED,
    SqlBookStore,
    extract_placeholders,
)
from niuma.modules.sqlbook.views.placeholder_dialog import PlaceholderDialog
from niuma.ui.theme import TEXT_MUTED, mark_kind, polish_combo
from niuma.ui.worker_threads import SqlSyntaxHighlighter


LogFn = Callable[[str, str], None]


class SqlBookModule(QWidget):
    """常用 SQL 管理：左侧分类树 + 中间 SQL 列表 + 右侧编辑器。"""

    def __init__(
        self,
        log_fn: LogFn,
        parent: Optional[QWidget] = None,
        store: Optional[SqlBookStore] = None,
    ) -> None:
        super().__init__(parent)
        self.log_fn = log_fn
        self._store = store or SqlBookStore()

        self._filter_category: str = ALL_CATEGORY
        self._filter_keyword: str = ""
        self._rows: List[Dict[str, Any]] = []
        self._current_id: Optional[str] = None
        self._current_updated_at: str = ""
        self._dirty = False
        self._suspend_dirty = False

        self._build_ui()
        self._refresh_all()
        self._log(
            "INFO",
            f"常用 SQL 管理已加载：{len(self._store.entries())} 条 SQL，"
            f"{len(self._store.categories())} 个分类。",
        )

    # ------------------------------------------------------------------
    # 界面
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(10)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)
        splitter.addWidget(self._build_category_card())
        splitter.addWidget(self._build_list_card())
        splitter.addWidget(self._build_editor_card())
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 0)
        splitter.setStretchFactor(2, 1)
        splitter.setSizes([240, 310, 640])
        outer.addWidget(splitter, 1)

        self.lbl_status = QLabel("就绪")
        self.lbl_status.setObjectName("muted")
        outer.addWidget(self.lbl_status)

    def _card_title(self, text: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName("summaryLabel")
        return label

    def _muted_label(self, text: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName("muted")
        label.setWordWrap(True)
        return label

    def _build_category_card(self) -> QWidget:
        card = QFrame()
        card.setObjectName("card")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(8)

        layout.addWidget(self._card_title("分类"))
        layout.addWidget(self._muted_label("按分类筛选常用 SQL"))

        self.ed_search = QLineEdit()
        self.ed_search.setPlaceholderText("搜索标题 / SQL / 标签 / 说明")
        self.ed_search.setClearButtonEnabled(True)
        layout.addWidget(self.ed_search)

        self.tree_categories = QTreeWidget()
        self.tree_categories.setHeaderHidden(True)
        self.tree_categories.setColumnCount(1)
        self.tree_categories.setUniformRowHeights(True)
        self.tree_categories.setIndentation(14)
        self.tree_categories.setSelectionMode(
            QTreeWidget.SelectionMode.SingleSelection
        )
        layout.addWidget(self.tree_categories, 1)

        buttons = QHBoxLayout()
        buttons.setSpacing(6)
        self.btn_add_category = QPushButton("新建")
        self.btn_add_category.setToolTip("新建分类")
        self.btn_rename_category = QPushButton("重命名")
        self.btn_rename_category.setToolTip("重命名当前选中的分类")
        self.btn_delete_category = QPushButton("删除")
        self.btn_delete_category.setToolTip("删除当前选中的分类")
        mark_kind(self.btn_delete_category, "danger")
        buttons.addWidget(self.btn_add_category)
        buttons.addWidget(self.btn_rename_category)
        buttons.addWidget(self.btn_delete_category)
        layout.addLayout(buttons)

        layout.addWidget(
            self._muted_label(
                "提示：SQL 中用 {{变量}} 占位，复制时会弹窗填值并替换。"
            )
        )

        self.ed_search.textChanged.connect(self._on_search_changed)
        self.tree_categories.currentItemChanged.connect(
            lambda _cur, _prev: self._on_category_changed()
        )
        self.btn_add_category.clicked.connect(self._add_category)
        self.btn_rename_category.clicked.connect(self._rename_category)
        self.btn_delete_category.clicked.connect(self._delete_category)
        return card

    def _build_list_card(self) -> QWidget:
        card = QFrame()
        card.setObjectName("card")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(8)

        header = QHBoxLayout()
        header.setSpacing(8)
        header.addWidget(self._card_title("SQL 列表"))
        header.addStretch()
        self.lbl_list_info = QLabel("0 条")
        self.lbl_list_info.setObjectName("muted")
        header.addWidget(self.lbl_list_info)
        layout.addLayout(header)

        self.tbl_entries = QTableWidget(0, 2)
        self.tbl_entries.setHorizontalHeaderLabels(["标题", "分类"])
        self._polish_table(self.tbl_entries)
        header_view = self.tbl_entries.horizontalHeader()
        header_view.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header_view.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        self.tbl_entries.setColumnWidth(1, 76)
        layout.addWidget(self.tbl_entries, 1)

        self.tbl_entries.itemSelectionChanged.connect(
            self._on_table_selection_changed
        )
        return card

    def _build_editor_card(self) -> QWidget:
        card = QFrame()
        card.setObjectName("card")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)

        header = QHBoxLayout()
        header.setSpacing(8)
        self.lbl_editor_title = self._card_title("编辑 SQL")
        header.addWidget(self.lbl_editor_title)
        header.addStretch()
        self.lbl_updated = QLabel("")
        self.lbl_updated.setObjectName("muted")
        header.addWidget(self.lbl_updated)
        layout.addLayout(header)

        form = QGridLayout()
        form.setHorizontalSpacing(8)
        form.setVerticalSpacing(8)

        self.ed_title = QLineEdit()
        self.ed_title.setPlaceholderText("例如：按状态统计数据量")

        self.cb_category = QComboBox()
        self.cb_category.setEditable(False)
        polish_combo(self.cb_category, 10)

        self.ed_tags = QLineEdit()
        self.ed_tags.setPlaceholderText("多个标签用逗号分隔，如 Oracle, 统计")

        self.ed_desc = QLineEdit()
        self.ed_desc.setPlaceholderText("用途 / 注意事项（可选）")

        self.ed_sql = QPlainTextEdit()
        self.ed_sql.setObjectName("sqlPreview")
        self.ed_sql.setPlaceholderText("SELECT ...")
        self.ed_sql.setMinimumHeight(160)
        SqlSyntaxHighlighter(self.ed_sql.document())
        try:
            advance = QFontMetricsF(self.ed_sql.font()).horizontalAdvance(" ")
            self.ed_sql.setTabStopDistance(advance * 4)
        except Exception:
            pass

        form.addWidget(QLabel("标题"), 0, 0)
        form.addWidget(self.ed_title, 0, 1, 1, 3)
        form.addWidget(QLabel("分类"), 1, 0)
        form.addWidget(self.cb_category, 1, 1)
        form.addWidget(QLabel("标签"), 1, 2)
        form.addWidget(self.ed_tags, 1, 3)
        form.addWidget(QLabel("说明"), 2, 0)
        form.addWidget(self.ed_desc, 2, 1, 1, 3)

        sql_header = QHBoxLayout()
        sql_header.setSpacing(8)
        sql_header.addWidget(QLabel("SQL 语句"))
        sql_header.addStretch()
        hint = QLabel("支持 {{变量}} 占位符，复制时弹窗填值")
        hint.setStyleSheet(f"color: {TEXT_MUTED};")
        sql_header.addWidget(hint)
        form.addLayout(sql_header, 3, 0, 1, 4)
        form.addWidget(self.ed_sql, 4, 0, 1, 4)
        form.setRowStretch(4, 1)
        form.setColumnStretch(1, 1)
        form.setColumnStretch(3, 1)
        layout.addLayout(form, 1)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        self.btn_new = QPushButton("新建")
        self.btn_save = QPushButton("保存")
        mark_kind(self.btn_save, "primary")
        self.btn_copy = QPushButton("复制 SQL")
        self.btn_delete = QPushButton("删除")
        mark_kind(self.btn_delete, "danger")
        self.btn_import = QPushButton("导入")
        mark_kind(self.btn_import, "ghost")
        self.btn_export = QPushButton("导出")
        mark_kind(self.btn_export, "ghost")
        buttons.addWidget(self.btn_new)
        buttons.addWidget(self.btn_save)
        buttons.addWidget(self.btn_copy)
        buttons.addWidget(self.btn_delete)
        buttons.addStretch()
        buttons.addWidget(self.btn_import)
        buttons.addWidget(self.btn_export)
        layout.addLayout(buttons)

        self.ed_title.textChanged.connect(self._on_field_edited)
        self.ed_tags.textChanged.connect(self._on_field_edited)
        self.ed_desc.textChanged.connect(self._on_field_edited)
        self.ed_sql.textChanged.connect(self._on_field_edited)
        self.cb_category.currentIndexChanged.connect(self._on_field_edited)
        self.btn_new.clicked.connect(self._new_current)
        self.btn_save.clicked.connect(self._save_current)
        self.btn_copy.clicked.connect(self._copy_sql)
        self.btn_delete.clicked.connect(self._delete_current)
        self.btn_import.clicked.connect(self._import_json)
        self.btn_export.clicked.connect(self._export_json)

        self._save_shortcut = QShortcut(QKeySequence("Ctrl+S"), self)
        self._save_shortcut.setContext(
            Qt.ShortcutContext.WidgetWithChildrenShortcut
        )
        self._save_shortcut.activated.connect(self._save_current)
        return card

    @staticmethod
    def _polish_table(table: QTableWidget) -> None:
        table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.verticalHeader().setVisible(False)
        table.verticalHeader().setDefaultSectionSize(28)
        table.setAlternatingRowColors(False)

    # ------------------------------------------------------------------
    # 日志 / 状态
    # ------------------------------------------------------------------
    def _log(self, level: str, message: str) -> None:
        try:
            self.log_fn(level, message)
        except Exception:
            pass

    def _set_status(self, text: str) -> None:
        self.lbl_status.setText(text)

    # ------------------------------------------------------------------
    # 列表 / 分类刷新
    # ------------------------------------------------------------------
    def _refresh_all(self, prefer_id: Optional[str] = None) -> None:
        self._refresh_categories()
        self._refresh_list(prefer_id=prefer_id)

    def _refresh_categories(self, preferred: Optional[str] = None) -> None:
        categories = self._store.categories()
        counts = self._store.count_by_category()
        total = len(self._store.entries())

        blocker = QSignalBlocker(self.tree_categories)
        self.tree_categories.clear()
        root = QTreeWidgetItem([f"全部 ({total})"])
        root.setData(0, Qt.ItemDataRole.UserRole, ALL_CATEGORY)
        self.tree_categories.addTopLevelItem(root)
        items: Dict[str, QTreeWidgetItem] = {ALL_CATEGORY: root}
        for cat in categories:
            child = QTreeWidgetItem([f"{cat} ({counts.get(cat, 0)})"])
            child.setData(0, Qt.ItemDataRole.UserRole, cat)
            root.addChild(child)
            items[cat] = child
        root.setExpanded(True)

        desired = preferred or self._filter_category
        if desired not in items:
            desired = ALL_CATEGORY
        self._filter_category = desired
        self.tree_categories.setCurrentItem(items[desired])
        items[desired].setSelected(True)
        del blocker

    def _refresh_list(self, prefer_id: Optional[str] = None) -> None:
        rows = self._store.filter_entries(
            category=self._filter_category,
            keyword=self._filter_keyword,
        )
        ids = [entry["id"] for entry in rows]
        self._rows = rows

        blocker = QSignalBlocker(self.tbl_entries)
        self.tbl_entries.setRowCount(0)
        for row_index, entry in enumerate(rows):
            self.tbl_entries.insertRow(row_index)
            title_item = QTableWidgetItem(entry["title"])
            title_item.setData(Qt.ItemDataRole.UserRole, entry["id"])
            tip_lines = [entry["title"]]
            if entry["description"]:
                tip_lines.append(entry["description"])
            if entry["tags"]:
                tip_lines.append("标签：" + "、".join(entry["tags"]))
            tip_lines.append("更新时间：" + entry["updated_at"])
            title_item.setToolTip("\n".join(tip_lines))
            cat_item = QTableWidgetItem(entry["category"])
            cat_item.setToolTip(entry["category"])
            self.tbl_entries.setItem(row_index, 0, title_item)
            self.tbl_entries.setItem(row_index, 1, cat_item)
        self.lbl_list_info.setText(f"{len(rows)} 条")

        if self._dirty:
            # 有未保存修改时只刷新列表，不覆盖右侧编辑区
            self.tbl_entries.clearSelection()
            self.tbl_entries.setCurrentItem(None)
            del blocker
            return

        target_id: Optional[str] = None
        if prefer_id and prefer_id in ids:
            target_id = prefer_id
        elif self._current_id and self._current_id in ids:
            target_id = self._current_id
        elif ids:
            target_id = ids[0]

        if target_id is None:
            del blocker
            self._start_new(
                seed_category=(
                    self._filter_category
                    if self._filter_category != ALL_CATEGORY
                    else None
                )
            )
            return

        target_row = ids.index(target_id)
        self.tbl_entries.setCurrentCell(target_row, 0)
        self.tbl_entries.selectRow(target_row)
        del blocker
        self._load_entry(target_id)

    # ------------------------------------------------------------------
    # 编辑区状态
    # ------------------------------------------------------------------
    def _sync_category_combo(self, selected: str) -> None:
        categories = self._store.categories()
        if selected and selected not in categories:
            categories = categories + [selected]
        blocker = QSignalBlocker(self.cb_category)
        self.cb_category.clear()
        for cat in categories:
            self.cb_category.addItem(cat)
        index = self.cb_category.findText(selected)
        if index < 0 and self.cb_category.count():
            index = 0
        self.cb_category.setCurrentIndex(max(index, 0))
        del blocker

    def _set_form_fields(
        self, title: str, category: str, tags: str, desc: str, sql: str
    ) -> None:
        self._suspend_dirty = True
        try:
            self.ed_title.setText(title)
            self._sync_category_combo(category)
            self.ed_tags.setText(tags)
            self.ed_desc.setText(desc)
            self.ed_sql.setPlainText(sql)
        finally:
            self._suspend_dirty = False

    def _load_entry(self, entry_id: str) -> None:
        entry = self._store.get_entry(entry_id)
        if entry is None:
            self._start_new()
            return
        self._current_id = entry["id"]
        self._current_updated_at = entry["updated_at"]
        self._set_form_fields(
            entry["title"],
            entry["category"],
            ", ".join(entry["tags"]),
            entry["description"],
            entry["sql"],
        )
        self._set_dirty(False)
        self._update_buttons()

    def _start_new(self, seed_category: Optional[str] = None) -> None:
        categories = self._store.categories()
        if seed_category in categories:
            seed = str(seed_category)
        elif self._filter_category in categories:
            seed = self._filter_category
        else:
            seed = categories[0] if categories else UNCATEGORIZED
        self._current_id = None
        self._current_updated_at = ""
        self._set_form_fields("", seed, "", "", "")
        blocker = QSignalBlocker(self.tbl_entries)
        self.tbl_entries.clearSelection()
        self.tbl_entries.setCurrentItem(None)
        del blocker
        self._set_dirty(False)
        self._update_buttons()

    def _set_dirty(self, value: bool) -> None:
        self._dirty = bool(value)
        self._update_header()

    def _update_header(self) -> None:
        base = "新建 SQL" if self._current_id is None else "编辑 SQL"
        if self._dirty:
            base += " *"
        self.lbl_editor_title.setText(base)
        if self._current_id and self._current_updated_at:
            self.lbl_updated.setText(f"最近更新：{self._current_updated_at}")
        else:
            self.lbl_updated.setText("")

    def _update_buttons(self) -> None:
        self.btn_delete.setEnabled(self._current_id is not None)

    def _on_field_edited(self, *_args: Any) -> None:
        if self._suspend_dirty:
            return
        if not self._dirty:
            self._dirty = True
            self._update_header()

    def _reselect_current_row(self) -> None:
        blocker = QSignalBlocker(self.tbl_entries)
        target = -1
        if self._current_id:
            for row in range(self.tbl_entries.rowCount()):
                item = self.tbl_entries.item(row, 0)
                if item is not None and item.data(Qt.ItemDataRole.UserRole) == self._current_id:
                    target = row
                    break
        if target >= 0:
            self.tbl_entries.setCurrentCell(target, 0)
            self.tbl_entries.selectRow(target)
        else:
            self.tbl_entries.clearSelection()
            self.tbl_entries.setCurrentItem(None)
        del blocker

    def _maybe_leave_current(self) -> bool:
        """有未保存修改时询问保存/不保存/取消；返回 False 表示留在当前编辑。"""
        if not self._dirty:
            return True
        box = QMessageBox(self)
        box.setWindowTitle("未保存的修改")
        box.setIcon(QMessageBox.Icon.Question)
        title = self.ed_title.text().strip() or "未命名 SQL"
        box.setText(f"「{title}」有未保存的修改，是否保存？")
        btn_save = box.addButton("保存", QMessageBox.ButtonRole.AcceptRole)
        btn_discard = box.addButton(
            "不保存", QMessageBox.ButtonRole.DestructiveRole
        )
        box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(btn_save)
        box.exec()
        clicked = box.clickedButton()
        if clicked is btn_save:
            return self._save_current()
        if clicked is btn_discard:
            self._set_dirty(False)
            return True
        return False

    # ------------------------------------------------------------------
    # 交互事件
    # ------------------------------------------------------------------
    def _on_search_changed(self, text: str) -> None:
        self._filter_keyword = text.strip()
        self._refresh_list()

    def _on_category_changed(self) -> None:
        item = self.tree_categories.currentItem()
        if item is None:
            return
        cat = str(item.data(0, Qt.ItemDataRole.UserRole) or ALL_CATEGORY)
        if cat == self._filter_category:
            return
        self._filter_category = cat
        self._refresh_list()
        label = "全部" if cat == ALL_CATEGORY else cat
        self._set_status(f"当前分类：{label}")

    def _on_table_selection_changed(self) -> None:
        row = self.tbl_entries.currentRow()
        if row < 0:
            return
        item = self.tbl_entries.item(row, 0)
        if item is None:
            return
        entry_id = str(item.data(Qt.ItemDataRole.UserRole) or "")
        if not entry_id or entry_id == self._current_id:
            return
        if not self._maybe_leave_current():
            self._reselect_current_row()
            return
        self._load_entry(entry_id)
        self._set_status(f"已打开：{self.ed_title.text().strip()}")

    # ------------------------------------------------------------------
    # 条目操作
    # ------------------------------------------------------------------
    def _editor_values(self) -> Dict[str, str]:
        return {
            "title": self.ed_title.text().strip(),
            "category": self.cb_category.currentText().strip() or UNCATEGORIZED,
            "tags": self.ed_tags.text(),
            "description": self.ed_desc.text(),
            "sql": self.ed_sql.toPlainText(),
        }

    def _save_current(self) -> bool:
        values = self._editor_values()
        if not values["title"]:
            QMessageBox.warning(self, "提示", "请填写 SQL 标题。")
            self.ed_title.setFocus()
            return False
        if not values["sql"].strip():
            QMessageBox.warning(self, "提示", "请填写 SQL 内容。")
            self.ed_sql.setFocus()
            return False
        try:
            if self._current_id is None:
                entry = self._store.create_entry(**values)
                action = "新建"
            else:
                entry = self._store.update_entry(self._current_id, **values)
                action = "更新"
            self._store.save()
        except ValueError as exc:
            QMessageBox.warning(self, "提示", str(exc))
            return False
        except (OSError, KeyError) as exc:
            QMessageBox.critical(self, "保存失败", str(exc))
            self._log("ERROR", f"保存 SQL 失败：{exc}")
            return False

        self._current_id = entry["id"]
        self._current_updated_at = entry["updated_at"]
        self._set_dirty(False)
        self._refresh_all(prefer_id=entry["id"])
        self._log("SUCCESS", f"已保存 SQL「{entry['title']}」（{action}）。")
        self._set_status(f"已保存：{entry['title']}")
        return True

    def _new_current(self) -> None:
        if not self._maybe_leave_current():
            return
        self._start_new(
            seed_category=(
                self._filter_category
                if self._filter_category != ALL_CATEGORY
                else None
            )
        )
        self.ed_title.setFocus()
        self._set_status("新建 SQL")

    def _copy_sql(self) -> None:
        sql = self.ed_sql.toPlainText()
        if not sql.strip() and self._current_id:
            entry = self._store.get_entry(self._current_id)
            if entry is not None:
                sql = entry["sql"]
        if not sql.strip():
            QMessageBox.warning(self, "提示", "当前没有可复制的 SQL。")
            return

        placeholders = extract_placeholders(sql)
        if placeholders:
            dialog = PlaceholderDialog(sql, placeholders, self)
            if dialog.exec() != QDialog.DialogCode.Accepted:
                self._set_status("已取消复制。")
                return
            rendered = dialog.rendered_sql()
        else:
            rendered = sql

        QApplication.clipboard().setText(rendered)
        title = self.ed_title.text().strip() or "未命名 SQL"
        if placeholders:
            self._log(
                "SUCCESS",
                f"已复制 SQL「{title}」（替换 {len(placeholders)} 个变量）。",
            )
            self._set_status(f"已复制：{title}（已替换变量）")
        else:
            self._log("SUCCESS", f"已复制 SQL「{title}」到剪贴板。")
            self._set_status(f"已复制：{title}")

    def _delete_current(self) -> None:
        if self._current_id is None:
            return
        entry = self._store.get_entry(self._current_id) or {}
        title = str(entry.get("title") or self.ed_title.text().strip())
        answer = QMessageBox.question(
            self,
            "删除 SQL",
            f"确定删除 SQL「{title}」？此操作不可恢复。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            self._store.delete_entry(self._current_id)
            self._store.save()
        except OSError as exc:
            QMessageBox.critical(self, "删除失败", str(exc))
            self._log("ERROR", f"删除 SQL 失败：{exc}")
            return
        self._set_dirty(False)
        self._current_id = None
        self._current_updated_at = ""
        self._refresh_all()
        self._log("INFO", f"已删除 SQL「{title}」。")
        self._set_status(f"已删除：{title}")

    # ------------------------------------------------------------------
    # 分类操作
    # ------------------------------------------------------------------
    def _selected_category(self) -> str:
        item = self.tree_categories.currentItem()
        if item is None:
            return ALL_CATEGORY
        return str(item.data(0, Qt.ItemDataRole.UserRole) or ALL_CATEGORY)

    def _add_category(self) -> None:
        name, ok = QInputDialog.getText(self, "新建分类", "分类名称：")
        if not ok:
            return
        try:
            clean = self._store.add_category(name)
            self._store.save()
        except ValueError as exc:
            QMessageBox.warning(self, "提示", str(exc))
            return
        except OSError as exc:
            QMessageBox.critical(self, "保存失败", str(exc))
            return
        self._log("INFO", f"已新建分类「{clean}」。")
        self._filter_category = clean
        self._refresh_all()
        self._set_status(f"已新建分类：{clean}")

    def _rename_category(self) -> None:
        category = self._selected_category()
        if category == ALL_CATEGORY:
            QMessageBox.warning(self, "提示", "请先选择一个具体分类。")
            return
        if not self._maybe_leave_current():
            return
        new_name, ok = QInputDialog.getText(
            self, "重命名分类", "新的分类名称：", text=category
        )
        if not ok:
            return
        try:
            clean = self._store.rename_category(category, new_name)
            self._store.save()
        except ValueError as exc:
            QMessageBox.warning(self, "提示", str(exc))
            return
        except OSError as exc:
            QMessageBox.critical(self, "保存失败", str(exc))
            return
        self._log("INFO", f"分类「{category}」已重命名为「{clean}」。")
        self._filter_category = clean
        self._refresh_all(prefer_id=self._current_id)
        self._set_status(f"已重命名分类：{category} → {clean}")

    def _delete_category(self) -> None:
        category = self._selected_category()
        if category == ALL_CATEGORY:
            QMessageBox.warning(self, "提示", "请先选择一个具体分类。")
            return
        counts = self._store.count_by_category()
        count = counts.get(category, 0)
        if category == UNCATEGORIZED and count > 0:
            QMessageBox.warning(
                self,
                "提示",
                f"「{UNCATEGORIZED}」下有 {count} 条 SQL，"
                "请先修改这些 SQL 的分类，再删除该分类。",
            )
            return
        if count > 0:
            message = (
                f"分类「{category}」下有 {count} 条 SQL，"
                f"删除后这些 SQL 将移动到「{UNCATEGORIZED}」。\n确定删除该分类？"
            )
        else:
            message = f"确定删除分类「{category}」？"
        if not self._maybe_leave_current():
            return
        answer = QMessageBox.question(
            self,
            "删除分类",
            message,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            moved = self._store.delete_category(category)
            self._store.save()
        except ValueError as exc:
            QMessageBox.warning(self, "提示", str(exc))
            return
        except OSError as exc:
            QMessageBox.critical(self, "保存失败", str(exc))
            return
        if moved:
            self._log(
                "INFO",
                f"已删除分类「{category}」，{moved} 条 SQL 移动到「{UNCATEGORIZED}」。",
            )
        else:
            self._log("INFO", f"已删除分类「{category}」。")
        self._filter_category = ALL_CATEGORY
        self._refresh_all(prefer_id=self._current_id)
        self._set_status(f"已删除分类：{category}")

    # ------------------------------------------------------------------
    # 导入导出
    # ------------------------------------------------------------------
    def _import_json(self) -> None:
        if not self._maybe_leave_current():
            return
        path, _ = QFileDialog.getOpenFileName(
            self,
            "导入 SQL",
            "",
            "JSON 文件 (*.json);;所有文件 (*)",
        )
        if not path:
            return
        try:
            summary = self._store.import_json(Path(path))
            self._store.save()
        except (ValueError, OSError) as exc:
            QMessageBox.critical(self, "导入失败", str(exc))
            self._log("ERROR", f"导入 SQL 失败：{exc}")
            return
        self._log(
            "INFO",
            f"已导入 SQL：新增 {summary['added']} 条，"
            f"更新 {summary['updated']} 条，"
            f"新增分类 {summary['categories_added']} 个。",
        )
        self._refresh_all(prefer_id=self._current_id)
        self._set_status(
            f"导入完成：新增 {summary['added']} 条，更新 {summary['updated']} 条"
        )

    def _export_json(self) -> None:
        default_name = (
            f"常用SQL_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
        )
        path, _ = QFileDialog.getSaveFileName(
            self,
            "导出 SQL",
            default_name,
            "JSON 文件 (*.json)",
        )
        if not path:
            return
        if not path.lower().endswith(".json"):
            path += ".json"
        try:
            count = self._store.export_json(Path(path))
        except OSError as exc:
            QMessageBox.critical(self, "导出失败", str(exc))
            self._log("ERROR", f"导出 SQL 失败：{exc}")
            return
        self._log("SUCCESS", f"已导出 {count} 条 SQL：{path}")
        self._set_status(f"已导出到：{path}")
