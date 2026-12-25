"""业务词典编辑 / 导入 / 导出对话框。"""

from __future__ import annotations

import re
from typing import Any, Dict, Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QButtonGroup,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QRadioButton,
    QVBoxLayout,
    QWidget,
)

from niuma.modules.forge.views.common import (
    copy_to_clipboard,
    error_text,
    muted_label,
    primary_button,
)


def split_aliases(text: str) -> list:
    return [part.strip() for part in re.split(r"[，,、\n]+", text or "") if part.strip()]


class GlossaryEditDialog(QDialog):
    """新增 / 编辑业务术语词条。"""

    def __init__(
        self,
        parent: QWidget,
        module: Any,
        entry: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(parent)
        self.module = module
        self.entry = entry
        self.setWindowTitle("编辑词条" if entry else "新增词条")
        self.resize(580, 560)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 16, 18, 16)
        outer.setSpacing(10)

        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft)
        form.setSpacing(8)
        self.ed_term = QLineEdit()
        self.ed_term.setPlaceholderText("例如：部门")
        self.ed_aliases = QLineEdit()
        self.ed_aliases.setPlaceholderText("例如：组织，科室，部门名称")
        self.ed_definition = QPlainTextEdit()
        self.ed_definition.setPlaceholderText("面向业务人员的清晰口径说明")
        self.ed_definition.setFixedHeight(64)
        self.ed_mapping = QLineEdit()
        self.ed_mapping.setPlaceholderText("例如：SysDeptEnum / sys_dept.dept_id")
        self.ed_boundary = QPlainTextEdit()
        self.ed_boundary.setPlaceholderText("例如：部门不含虚拟组织，停用部门不参与统计")
        self.ed_boundary.setFixedHeight(64)

        form.addRow("标准业务术语*", self.ed_term)
        form.addRow("口语别名（逗号 / 顿号分隔）", self.ed_aliases)
        form.addRow("口径说明", self.ed_definition)
        form.addRow("系统代码映射（枚举类 / 字段 / 表）", self.ed_mapping)
        form.addRow("常见误解与边界提醒", self.ed_boundary)
        outer.addLayout(form)

        project = module.current_project()
        self.rb_global = QRadioButton("全局词典（所有项目可用）")
        proj_name = project["name"] if project else ""
        self.rb_project = QRadioButton(f"当前项目{('（' + proj_name + '）') if proj_name else ''}")
        self.rb_project.setEnabled(project is not None)
        self.scope_group = QButtonGroup(self)
        self.scope_group.addButton(self.rb_global)
        self.scope_group.addButton(self.rb_project)
        scope_row = QVBoxLayout()
        scope_row.addWidget(self.rb_global)
        scope_row.addWidget(self.rb_project)
        outer.addLayout(scope_row)

        if entry:
            self.ed_term.setText(entry.get("bizTerm", ""))
            self.ed_aliases.setText("，".join(entry.get("aliases") or []))
            self.ed_definition.setPlainText(entry.get("definition", ""))
            self.ed_mapping.setText(entry.get("codeMapping", ""))
            self.ed_boundary.setPlainText(entry.get("boundaryNotes", ""))
            if entry.get("projectId") is not None:
                self.rb_project.setChecked(True)
            else:
                self.rb_global.setChecked(True)
        else:
            if module.current_project_id is not None and getattr(module, "_glossary_prefer_project", False):
                self.rb_project.setChecked(True)
            else:
                self.rb_global.setChecked(True)

        outer.addStretch(1)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        btn_cancel = QPushButton("取消")
        btn_cancel.clicked.connect(self.reject)
        self.btn_save = primary_button("保存")
        self.btn_save.clicked.connect(self._save)
        buttons.addWidget(btn_cancel)
        buttons.addWidget(self.btn_save)
        outer.addLayout(buttons)

    def _save(self) -> None:
        term = self.ed_term.text().strip()
        if not term:
            QMessageBox.warning(self, "提示", "请填写标准业务术语")
            return
        if self.rb_project.isChecked():
            project_id = self.module.current_project_id
            if project_id is None:
                QMessageBox.warning(self, "提示", "尚未选择当前项目，无法绑定项目词典")
                return
        else:
            project_id = None
        payload: Dict[str, Any] = {
            "projectId": project_id,
            "bizTerm": term,
            "aliases": split_aliases(self.ed_aliases.text()),
            "definition": self.ed_definition.toPlainText().strip(),
            "codeMapping": self.ed_mapping.text().strip(),
            "boundaryNotes": self.ed_boundary.toPlainText().strip(),
        }
        if self.entry and self.entry.get("id") is not None:
            payload["id"] = self.entry["id"]
        try:
            self.module.store.upsert_glossary(payload)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "保存失败", error_text(exc))
            return
        self.module.notify("SUCCESS", "词条已保存")
        self.accept()


class GlossaryImportDialog(QDialog):
    """粘贴 JSON 导入业务词典（同作用域同名术语自动跳过）。"""

    def __init__(self, parent: QWidget, module: Any) -> None:
        super().__init__(parent)
        self.module = module
        self.setWindowTitle("导入业务词典 JSON")
        self.resize(680, 520)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 16, 18, 16)
        outer.setSpacing(10)

        project = module.current_project()
        self.rb_global = QRadioButton("导入为全局词典")
        self.rb_project = QRadioButton(
            f"导入到当前项目{('（' + project['name'] + '）') if project else ''}"
        )
        self.rb_project.setEnabled(project is not None)
        self.rb_global.setChecked(True)
        self.scope_group = QButtonGroup(self)
        self.scope_group.addButton(self.rb_global)
        self.scope_group.addButton(self.rb_project)
        scope_row = QHBoxLayout()
        scope_row.addWidget(self.rb_global)
        scope_row.addWidget(self.rb_project)
        scope_row.addStretch(1)
        outer.addLayout(scope_row)

        self.ed_text = QPlainTextEdit()
        self.ed_text.setPlaceholderText(
            '粘贴 JSON 数组，例如：[{ "bizTerm": "部门", "aliases": ["科室"], '
            '"definition": "……", "codeMapping": "sys_dept.dept_id", "boundaryNotes": "……" }]'
        )
        outer.addWidget(self.ed_text, 1)
        outer.addWidget(muted_label("同名业务术语（同作用域）会被自动跳过，不会覆盖已有词条。"))

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        btn_cancel = QPushButton("取消")
        btn_cancel.clicked.connect(self.reject)
        self.btn_import = primary_button("开始导入")
        self.btn_import.clicked.connect(self._import)
        buttons.addWidget(btn_cancel)
        buttons.addWidget(self.btn_import)
        outer.addLayout(buttons)

    def _import(self) -> None:
        if not self.ed_text.toPlainText().strip():
            QMessageBox.warning(self, "提示", "请粘贴词典 JSON")
            return
        if self.rb_project.isChecked():
            project_id = self.module.current_project_id
            if project_id is None:
                QMessageBox.warning(self, "提示", "尚未选择当前项目，无法导入到项目词典")
                return
        else:
            project_id = None
        try:
            imported, skipped = self.module.store.import_glossary_text(
                self.ed_text.toPlainText(), project_id
            )
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "导入失败", error_text(exc))
            return
        self.module.notify("SUCCESS", f"导入完成：新增 {imported} 条，跳过重复 {skipped} 条")
        self.accept()


class GlossaryExportDialog(QDialog):
    """展示导出 JSON 并支持复制。"""

    def __init__(self, parent: QWidget, module: Any, text: str) -> None:
        super().__init__(parent)
        self.module = module
        self.setWindowTitle("导出业务词典 JSON")
        self.resize(680, 520)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 16, 18, 16)
        outer.setSpacing(10)
        self.ed_text = QPlainTextEdit()
        self.ed_text.setReadOnly(True)
        self.ed_text.setPlainText(text or "[]")
        outer.addWidget(self.ed_text, 1)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        btn_close = QPushButton("关闭")
        btn_close.clicked.connect(self.accept)
        btn_copy = primary_button("复制 JSON")
        btn_copy.clicked.connect(self._copy)
        buttons.addWidget(btn_close)
        buttons.addWidget(btn_copy)
        outer.addLayout(buttons)

    def _copy(self) -> None:
        copy_to_clipboard(self.ed_text.toPlainText())
        self.module.notify("SUCCESS", "已复制到剪贴板")
