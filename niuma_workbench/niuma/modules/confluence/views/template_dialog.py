"""知识库发布模板编辑对话框（可视化 + 高级 HTML）。"""

from __future__ import annotations

from typing import List, Optional

from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QFontDatabase,
    QTextCharFormat,
    QTextCursor,
    QTextListFormat,
    QTextTableFormat,
)
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QTabWidget,
    QTextEdit,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from niuma.modules.confluence.services.release_template import (
    DEFAULT_PAGE_TEMPLATE,
    TEMPLATE_PLACEHOLDERS,
)
from niuma.modules.confluence.services.template_html import (
    editor_html_to_storage,
    storage_to_editor_html,
)
from niuma.ui.theme import GOLD, TEXT_MUTED, mark_kind


_CONFLUENCE_CSS = """
body { font-family: 'Microsoft YaHei UI', 'Microsoft YaHei', Arial, sans-serif;
       font-size: 14px; color: #172B4D; }
h1 { font-size: 24px; color: #172B4D; }
h2 { font-size: 20px; color: #172B4D; }
h3 { font-size: 16px; color: #172B4D; }
p { margin-top: 8px; margin-bottom: 8px; }
table { border-collapse: collapse; }
th, td { border: 1px solid #DFE1E6; padding: 6px 8px; }
th { background-color: #F4F5F7; font-weight: bold; }
pre { background-color: #F4F5F7; padding: 8px; }
a { color: #0052CC; }
"""

_VISUAL_STYLE = """
QTextEdit#confluenceEditor {
    background: #FFFFFF;
    color: #172B4D;
    border: 1px solid #DFE1E6;
    border-radius: 6px;
    padding: 4px;
    selection-background-color: #B3D4FF;
}
"""


class TemplateEditorDialog(QDialog):
    """编辑 / 新建 / 删除知识库发布模板。"""

    def __init__(
        self,
        name: str,
        content: str,
        existing_names: List[str],
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._original_name = name
        self._existing_names = set(existing_names)
        self._action = ""
        self._result_name = name
        self._result_content = content
        self._pristine_content = content
        self._visual_dirty = False

        self.setWindowTitle("编辑知识库发布模板")
        self.resize(1120, 760)
        self._build_ui(name, content)

    # ------------------------------------------------------------------
    # 界面
    # ------------------------------------------------------------------
    def _build_ui(self, name: str, content: str) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)

        title = QLabel(
            "可视化编辑像知识库页面一样操作；保存时自动清理为知识库 Storage Format。"
        )
        title.setStyleSheet(f"color: {GOLD}; font-weight: 600;")
        title.setWordWrap(True)
        layout.addWidget(title)

        name_row = QHBoxLayout()
        name_row.setSpacing(8)
        name_row.addWidget(QLabel("模板名称"))
        self.ed_name = QLineEdit(name)
        self.ed_name.setPlaceholderText("例如：默认发布模板")
        name_row.addWidget(self.ed_name, 1)
        layout.addLayout(name_row)

        hint_parts = [
            f"{key}：{desc}" for key, desc in TEMPLATE_PLACEHOLDERS.items()
        ]
        hint = QLabel("可用变量：\n" + "\n".join(hint_parts))
        hint.setWordWrap(True)
        hint.setStyleSheet(f"color: {TEXT_MUTED};")
        layout.addWidget(hint)

        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_visual_tab(content), "可视化编辑")
        self.tabs.addTab(self._build_raw_tab(content), "高级 HTML")
        self.tabs.currentChanged.connect(self._on_tab_changed)
        layout.addWidget(self.tabs, 1)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        self.btn_save = QPushButton("保存")
        mark_kind(self.btn_save, "primary")
        self.btn_save_as = QPushButton("另存为")
        self.btn_delete = QPushButton("删除")
        mark_kind(self.btn_delete, "danger")
        self.btn_restore = QPushButton("恢复默认内容")
        self.btn_cancel = QPushButton("取消")
        buttons.addWidget(self.btn_save)
        buttons.addWidget(self.btn_save_as)
        buttons.addWidget(self.btn_delete)
        buttons.addWidget(self.btn_restore)
        buttons.addStretch()
        buttons.addWidget(self.btn_cancel)
        layout.addLayout(buttons)

        self.btn_save.clicked.connect(self._save)
        self.btn_save_as.clicked.connect(self._save_as)
        self.btn_delete.clicked.connect(self._delete)
        self.btn_restore.clicked.connect(self._restore)
        self.btn_cancel.clicked.connect(self.reject)

        if len(self._existing_names) <= 1:
            self.btn_delete.setEnabled(False)
            self.btn_delete.setToolTip("至少保留一个模板")

    def _build_visual_tab(self, content: str) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 8, 0, 0)
        layout.setSpacing(6)

        toolbar = QHBoxLayout()
        toolbar.setSpacing(4)

        self.cb_block = QComboBox()
        for label, level in (
            ("正文", 0),
            ("标题 1", 1),
            ("标题 2", 2),
            ("标题 3", 3),
        ):
            self.cb_block.addItem(label, level)
        self.cb_block.setFixedWidth(88)
        toolbar.addWidget(self.cb_block)
        toolbar.addSpacing(4)

        self.btn_bold = self._tool_button("B", "加粗", checkable=True)
        self.btn_bold.setFont(self._font(bold=True))
        self.btn_italic = self._tool_button("I", "斜体", checkable=True)
        self.btn_italic.setFont(self._font(italic=True))
        self.btn_underline = self._tool_button("U", "下划线", checkable=True)
        self.btn_underline.setFont(self._font(underline=True))
        toolbar.addWidget(self.btn_bold)
        toolbar.addWidget(self.btn_italic)
        toolbar.addWidget(self.btn_underline)
        toolbar.addSpacing(6)

        self.btn_bullet = self._tool_button("• 列表", "项目符号列表")
        self.btn_bullet.setFixedWidth(62)
        self.btn_number = self._tool_button("1. 列表", "编号列表")
        self.btn_number.setFixedWidth(62)
        toolbar.addWidget(self.btn_bullet)
        toolbar.addWidget(self.btn_number)
        toolbar.addSpacing(6)

        self.btn_table = QPushButton("插入表格")
        self.btn_add_row = QPushButton("+ 行")
        self.btn_add_col = QPushButton("+ 列")
        self.btn_del_row = QPushButton("- 行")
        self.btn_del_col = QPushButton("- 列")
        self.btn_del_table = QPushButton("删除表格")
        self.btn_issue_table = QPushButton("插入 Issue 表")
        mark_kind(self.btn_issue_table, "ghost")
        for button in (
            self.btn_table,
            self.btn_add_row,
            self.btn_add_col,
            self.btn_del_row,
            self.btn_del_col,
            self.btn_del_table,
            self.btn_issue_table,
        ):
            button.setMinimumHeight(28)
            toolbar.addWidget(button)
        toolbar.addStretch()
        layout.addLayout(toolbar)

        self.editor = QTextEdit()
        self.editor.setObjectName("confluenceEditor")
        self.editor.setAcceptRichText(True)
        self.editor.setStyleSheet(_VISUAL_STYLE)
        self.editor.document().setDocumentMargin(18)
        self.editor.document().setDefaultFont(
            QFont("Microsoft YaHei UI", 10)
        )
        self.editor.document().setDefaultStyleSheet(_CONFLUENCE_CSS)
        self._load_visual(content)
        layout.addWidget(self.editor, 1)

        self.cb_block.currentIndexChanged.connect(self._apply_block_style)
        self.btn_bold.toggled.connect(self._toggle_bold)
        self.btn_italic.toggled.connect(self._toggle_italic)
        self.btn_underline.toggled.connect(self._toggle_underline)
        self.btn_bullet.clicked.connect(
            lambda: self._apply_list(QTextListFormat.Style.ListDisc)
        )
        self.btn_number.clicked.connect(
            lambda: self._apply_list(QTextListFormat.Style.ListDecimal)
        )
        self.btn_table.clicked.connect(self._insert_table)
        self.btn_add_row.clicked.connect(self._insert_row)
        self.btn_add_col.clicked.connect(self._insert_column)
        self.btn_del_row.clicked.connect(self._delete_row)
        self.btn_del_col.clicked.connect(self._delete_column)
        self.btn_del_table.clicked.connect(self._delete_table)
        self.btn_issue_table.clicked.connect(self._insert_issue_placeholder)
        self.editor.textChanged.connect(self._on_visual_changed)
        self.editor.cursorPositionChanged.connect(self._sync_toolbar_state)
        return page

    def _build_raw_tab(self, content: str) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 8, 0, 0)
        layout.setSpacing(6)
        hint = QLabel(
            "高级模式：直接编辑知识库 Storage Format。"
            "可视化模式不支持的 Confluence 宏请在这里编辑。"
        )
        hint.setStyleSheet(f"color: {TEXT_MUTED};")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.raw = QPlainTextEdit()
        self.raw.setPlainText(content)
        self.raw.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        fixed_font = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
        fixed_font.setPointSize(10)
        self.raw.setFont(fixed_font)
        layout.addWidget(self.raw, 1)
        return page

    @staticmethod
    def _font(
        bold: bool = False, italic: bool = False, underline: bool = False
    ) -> QFont:
        font = QFont("Microsoft YaHei UI", 9)
        font.setBold(bold)
        font.setItalic(italic)
        font.setUnderline(underline)
        return font

    def _tool_button(
        self, text: str, tooltip: str, checkable: bool = False
    ) -> QToolButton:
        button = QToolButton()
        button.setText(text)
        button.setToolTip(tooltip)
        button.setCheckable(checkable)
        button.setFixedSize(30, 28)
        return button

    # ------------------------------------------------------------------
    # 可视化编辑操作
    # ------------------------------------------------------------------
    def _load_visual(self, content: str) -> None:
        self._pristine_content = content
        self._visual_dirty = False
        self.editor.blockSignals(True)
        self.editor.setHtml(storage_to_editor_html(content))
        self.editor.blockSignals(False)
        self._visual_dirty = False

    def _on_visual_changed(self) -> None:
        self._visual_dirty = True

    def _visual_storage(self) -> str:
        if not self._visual_dirty:
            return self._pristine_content
        return editor_html_to_storage(self.editor.toHtml())

    def _current_content(self) -> str:
        if self.tabs.currentIndex() == 0:
            return self._visual_storage()
        return self.raw.toPlainText()

    def _on_tab_changed(self, index: int) -> None:
        if index == 1:
            content = self._visual_storage()
            self.raw.setPlainText(content)
            self._pristine_content = content
            self._visual_dirty = False
        else:
            raw = self.raw.toPlainText()
            if raw != self._pristine_content:
                self._load_visual(raw)

    def _merge_format(self, fmt: QTextCharFormat) -> None:
        cursor = self.editor.textCursor()
        if not cursor.hasSelection():
            cursor.select(QTextCursor.SelectionType.WordUnderCursor)
        cursor.mergeCharFormat(fmt)
        self.editor.mergeCurrentCharFormat(fmt)
        self.editor.setFocus()

    def _toggle_bold(self, checked: bool) -> None:
        fmt = QTextCharFormat()
        fmt.setFontWeight(
            QFont.Weight.Bold if checked else QFont.Weight.Normal
        )
        self._merge_format(fmt)

    def _toggle_italic(self, checked: bool) -> None:
        fmt = QTextCharFormat()
        fmt.setFontItalic(checked)
        self._merge_format(fmt)

    def _toggle_underline(self, checked: bool) -> None:
        fmt = QTextCharFormat()
        fmt.setFontUnderline(checked)
        self._merge_format(fmt)

    def _apply_block_style(self, _index: int) -> None:
        level = int(self.cb_block.currentData() or 0)
        cursor = self.editor.textCursor()
        fmt = cursor.blockFormat()
        fmt.setHeadingLevel(level)
        cursor.setBlockFormat(fmt)
        self.editor.setFocus()

    def _apply_list(self, style: QTextListFormat.Style) -> None:
        cursor = self.editor.textCursor()
        fmt = QTextListFormat()
        fmt.setStyle(style)
        cursor.createList(fmt)
        self.editor.setFocus()

    def _insert_table(self) -> None:
        rows, ok = QInputDialog.getInt(
            self, "插入表格", "行数（第一行作为表头）：", 3, 2, 30, 1
        )
        if not ok:
            return
        columns, ok = QInputDialog.getInt(
            self, "插入表格", "列数：", 3, 1, 10, 1
        )
        if not ok:
            return
        fmt = QTextTableFormat()
        fmt.setBorder(1)
        fmt.setBorderBrush(QBrush(QColor("#DFE1E6")))
        fmt.setCellSpacing(0)
        fmt.setCellPadding(4)
        self.editor.textCursor().insertTable(rows, columns, fmt)
        self.editor.setFocus()

    def _insert_row(self) -> None:
        cursor = self.editor.textCursor()
        table = cursor.currentTable()
        if table is None:
            QMessageBox.information(self, "提示", "请先把光标放在表格内。")
            return
        cell = table.cellAt(cursor)
        table.insertRows(cell.row() + 1, 1)
        self.editor.setFocus()

    def _insert_column(self) -> None:
        cursor = self.editor.textCursor()
        table = cursor.currentTable()
        if table is None:
            QMessageBox.information(self, "提示", "请先把光标放在表格内。")
            return
        cell = table.cellAt(cursor)
        table.insertColumns(cell.column() + 1, 1)
        self.editor.setFocus()

    def _delete_row(self) -> None:
        cursor = self.editor.textCursor()
        table = cursor.currentTable()
        if table is None:
            QMessageBox.information(self, "提示", "请先把光标放在表格内。")
            return
        if table.rows() <= 1:
            QMessageBox.information(self, "提示", "表格至少保留一行。")
            return
        cell = table.cellAt(cursor)
        row_index, col_index = cell.row(), cell.column()
        table.removeRows(row_index, 1)
        row = min(row_index, table.rows() - 1)
        self.editor.setTextCursor(
            table.cellAt(row, col_index).firstCursorPosition()
        )
        self.editor.setFocus()

    def _delete_column(self) -> None:
        cursor = self.editor.textCursor()
        table = cursor.currentTable()
        if table is None:
            QMessageBox.information(self, "提示", "请先把光标放在表格内。")
            return
        if table.columns() <= 1:
            QMessageBox.information(self, "提示", "表格至少保留一列。")
            return
        cell = table.cellAt(cursor)
        row_index, col_index = cell.row(), cell.column()
        table.removeColumns(col_index, 1)
        col = min(col_index, table.columns() - 1)
        self.editor.setTextCursor(
            table.cellAt(row_index, col).firstCursorPosition()
        )
        self.editor.setFocus()

    def _delete_table(self) -> None:
        cursor = self.editor.textCursor()
        table = cursor.currentTable()
        if table is None:
            QMessageBox.information(self, "提示", "请先把光标放在表格内。")
            return
        answer = QMessageBox.question(
            self,
            "删除表格",
            "确定删除当前表格？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        # Qt 没有 QTextTable.remove()；选中表格 frame 前后边界后删除，
        # 比只删单元格内容更彻底，不会留下空表格。
        start = max(0, table.firstPosition() - 1)
        end = table.lastPosition()
        selection = QTextCursor(self.editor.document())
        selection.setPosition(start)
        selection.setPosition(end, QTextCursor.MoveMode.KeepAnchor)
        selection.removeSelectedText()
        self.editor.setTextCursor(selection)
        self.editor.setFocus()

    def _insert_issue_placeholder(self) -> None:
        cursor = self.editor.textCursor()
        fmt = QTextCharFormat()
        fmt.setBackground(QColor("#FFF3C4"))
        fmt.setForeground(QColor("#04122E"))
        cursor.insertText("{{issue_table}}", fmt)
        cursor.insertBlock()
        self.editor.setTextCursor(cursor)
        self.editor.setFocus()

    def _sync_toolbar_state(self) -> None:
        cursor = self.editor.textCursor()
        char_format = cursor.charFormat()
        for button, active in (
            (self.btn_bold, char_format.fontWeight() >= QFont.Weight.Bold),
            (self.btn_italic, char_format.fontItalic()),
            (self.btn_underline, char_format.fontUnderline()),
        ):
            button.blockSignals(True)
            button.setChecked(bool(active))
            button.blockSignals(False)

        level = cursor.blockFormat().headingLevel()
        index = self.cb_block.findData(level)
        if index >= 0:
            self.cb_block.blockSignals(True)
            self.cb_block.setCurrentIndex(index)
            self.cb_block.blockSignals(False)

    # ------------------------------------------------------------------
    # 保存 / 删除 / 恢复
    # ------------------------------------------------------------------
    def _read_fields(self) -> Optional[tuple[str, str]]:
        name = self.ed_name.text().strip()
        content = self._current_content()
        if not name:
            QMessageBox.warning(self, "提示", "模板名称不能为空。")
            return None
        if not content.strip():
            QMessageBox.warning(self, "提示", "模板内容不能为空。")
            return None
        return name, content

    def _save(self) -> None:
        fields = self._read_fields()
        if fields is None:
            return
        name, content = fields
        if name != self._original_name and name in self._existing_names:
            QMessageBox.warning(
                self, "提示", f"模板「{name}」已存在，请换一个名称。"
            )
            return
        self._action = "save"
        self._result_name = name
        self._result_content = content
        self.accept()

    def _save_as(self) -> None:
        fields = self._read_fields()
        if fields is None:
            return
        name, content = fields
        if name in self._existing_names and name != self._original_name:
            QMessageBox.warning(
                self, "提示", f"模板「{name}」已存在，请换一个名称。"
            )
            return
        self._action = "save_as"
        self._result_name = name
        self._result_content = content
        self.accept()

    def _delete(self) -> None:
        if len(self._existing_names) <= 1:
            QMessageBox.warning(self, "提示", "至少保留一个模板。")
            return
        answer = QMessageBox.question(
            self,
            "删除模板",
            f"确定删除模板「{self._original_name}」？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self._action = "delete"
        self._result_name = self._original_name
        self._result_content = ""
        self.accept()

    def _restore(self) -> None:
        answer = QMessageBox.question(
            self,
            "恢复默认内容",
            "将模板内容恢复为默认八段式模板？模板名称保持不变。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer == QMessageBox.StandardButton.Yes:
            self.raw.setPlainText(DEFAULT_PAGE_TEMPLATE)
            self._load_visual(DEFAULT_PAGE_TEMPLATE)
            self.tabs.setCurrentIndex(0)

    def action(self) -> str:
        return self._action

    def template_name(self) -> str:
        return self._result_name

    def template_content(self) -> str:
        return self._result_content
