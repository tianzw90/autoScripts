"""规则编辑 / 踩坑提炼对话框。"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from niuma.modules.forge.constants import RULE_CATEGORIES, RULE_CATEGORY_LABELS, RULE_SEVERITY_LABELS
from niuma.modules.forge.views.common import (
    error_text,
    muted_label,
    primary_button,
    run_worker,
    section_title,
)
from niuma.ui.theme import mark_kind


def split_globs(text: str) -> List[str]:
    return [part.strip() for part in re.split(r"[\n,，]+", text or "") if part.strip()]


class RuleEditDialog(QDialog):
    """新增 / 编辑规则卡片。"""

    def __init__(
        self,
        parent: QWidget,
        project_id: int,
        rule: Optional[Dict[str, Any]] = None,
        draft: Optional[Dict[str, Any]] = None,
        project_name: str = "",
    ) -> None:
        super().__init__(parent)
        self.project_id = project_id
        self._rule_id: Optional[int] = None
        self._source = "manual"
        self.setWindowTitle("编辑规则卡片" if rule else "新增规则卡片")
        self.resize(680, 700)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 16, 18, 16)
        outer.setSpacing(10)

        if project_name:
            outer.addWidget(muted_label(f"目标项目：{project_name}"))

        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft)
        form.setSpacing(8)

        self.ed_key = QLineEdit()
        self.ed_key.setPlaceholderText("例如：no-edit-history-migration")
        self.ed_title = QLineEdit()
        self.ed_title.setPlaceholderText("一句话说明这条规则")

        self.cb_category = QComboBox()
        for value, label in RULE_CATEGORIES:
            self.cb_category.addItem(f"{label}（{value}）", value)
        self.cb_severity = QComboBox()
        for value in ("must", "should", "info"):
            self.cb_severity.addItem(f"{value}（{RULE_SEVERITY_LABELS[value]}）", value)
        self.cb_enforcement = QComboBox()
        for value, label in (
            ("prompt", "prompt（提示约束）"),
            ("hook", "hook（Hook 强拦截）"),
            ("hybrid", "hybrid（提示 + Hook）"),
        ):
            self.cb_enforcement.addItem(label, value)
        self.cb_enforcement.currentIndexChanged.connect(self._sync_hook_enabled)

        self.sp_sort = QSpinBox()
        self.sp_sort.setRange(0, 9999)

        self.ed_globs = QPlainTextEdit()
        self.ed_globs.setPlaceholderText("每行一个，全局填 **/*；例如：backend/**/*.java")
        self.ed_globs.setFixedHeight(58)

        self.ed_anti = QPlainTextEdit()
        self.ed_anti.setPlaceholderText("明确禁止的做法")
        self.ed_anti.setFixedHeight(58)

        self.ed_preferred = QPlainTextEdit()
        self.ed_preferred.setPlaceholderText("明确推荐的替代写法，可引用 @path/to/file")
        self.ed_preferred.setFixedHeight(84)

        self.ed_verify = QLineEdit()
        self.ed_verify.setPlaceholderText("例如：mvn test -Dtest=XxxTest")
        self.ed_hook = QLineEdit()
        self.ed_hook.setPlaceholderText("例如：GROUP_CONCAT")

        form.addRow("规则键（kebab-case，项目内唯一）*", self.ed_key)
        form.addRow("规则标题*", self.ed_title)
        form.addRow("分类", self.cb_category)
        form.addRow("级别", self.cb_severity)
        form.addRow("执行方式", self.cb_enforcement)
        form.addRow("排序（越小越靠前）", self.sp_sort)
        form.addRow("生效路径通配符（每行一个，全局填 **/*）", self.ed_globs)
        form.addRow("禁止项 / 反例", self.ed_anti)
        form.addRow("推荐做法与参考路径*", self.ed_preferred)
        form.addRow("专项验收命令（可选）", self.ed_verify)
        form.addRow("Hook 拦截规则（路径或正则）", self.ed_hook)
        outer.addLayout(form)

        self.chk_enabled = QCheckBox("启用该规则")
        self.chk_enabled.setChecked(True)
        outer.addWidget(self.chk_enabled)
        outer.addStretch(1)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        btn_cancel = QPushButton("取消")
        btn_cancel.clicked.connect(self.reject)
        self.btn_save = primary_button("保存规则")
        self.btn_save.clicked.connect(self._on_save)
        buttons.addWidget(btn_cancel)
        buttons.addWidget(self.btn_save)
        outer.addLayout(buttons)

        if rule:
            self._fill_from_rule(rule)
        elif draft:
            self._fill_from_draft(draft)
        else:
            self.ed_globs.setPlainText("**/*")
            self.sp_sort.setValue(100)
        self._sync_hook_enabled()

    # ------------------------------------------------------------------
    def _fill_from_rule(self, rule: Dict[str, Any]) -> None:
        self._rule_id = int(rule["id"])
        self._source = rule.get("source", "manual")
        self.ed_key.setText(rule.get("ruleKey", ""))
        self.ed_title.setText(rule.get("title", ""))
        self._set_combo_data(self.cb_category, rule.get("category", "general"))
        self._set_combo_data(self.cb_severity, rule.get("severity", "must"))
        self._set_combo_data(self.cb_enforcement, rule.get("enforcement", "prompt"))
        self.sp_sort.setValue(int(rule.get("sortOrder", 100)))
        self.ed_globs.setPlainText("\n".join(rule.get("scopeGlobs") or ["**/*"]))
        self.ed_anti.setPlainText(rule.get("antiPattern", ""))
        self.ed_preferred.setPlainText(rule.get("preferredPattern", ""))
        self.ed_verify.setText(rule.get("verifyCmd", "") or "")
        self.ed_hook.setText(rule.get("hookPattern", "") or "")
        self.chk_enabled.setChecked(bool(rule.get("enabled", True)))

    def _fill_from_draft(self, draft: Dict[str, Any]) -> None:
        self._rule_id = None
        self._source = draft.get("source", "lesson")
        self.ed_key.setText(draft.get("ruleKey", ""))
        self.ed_title.setText(draft.get("title", ""))
        self._set_combo_data(self.cb_category, draft.get("category", "general"))
        self._set_combo_data(self.cb_severity, draft.get("severity", "must"))
        self._set_combo_data(self.cb_enforcement, draft.get("enforcement", "prompt"))
        self.sp_sort.setValue(int(draft.get("sortOrder", 100)))
        self.ed_globs.setPlainText("\n".join(draft.get("scopeGlobs") or ["**/*"]))
        self.ed_anti.setPlainText(draft.get("antiPattern", ""))
        self.ed_preferred.setPlainText(draft.get("preferredPattern", ""))
        self.ed_verify.setText(draft.get("verifyCmd", "") or "")
        self.ed_hook.setText(draft.get("hookPattern", "") or "")
        self.chk_enabled.setChecked(bool(draft.get("enabled", True)))

    @staticmethod
    def _set_combo_data(combo: QComboBox, value: Any) -> None:
        idx = combo.findData(value)
        if idx >= 0:
            combo.setCurrentIndex(idx)

    def _sync_hook_enabled(self) -> None:
        self.ed_hook.setEnabled(self.cb_enforcement.currentData() != "prompt")

    def _on_save(self) -> None:
        if not self.ed_key.text().strip() or not self.ed_title.text().strip() or not self.ed_preferred.toPlainText().strip():
            QMessageBox.warning(self, "提示", "请填写规则键、标题与推荐做法")
            return
        self.accept()

    def payload(self) -> Dict[str, Any]:
        data: Dict[str, Any] = {
            "projectId": self.project_id,
            "ruleKey": self.ed_key.text().strip(),
            "title": self.ed_title.text().strip(),
            "category": self.cb_category.currentData(),
            "severity": self.cb_severity.currentData(),
            "enforcement": self.cb_enforcement.currentData(),
            "scopeGlobs": split_globs(self.ed_globs.toPlainText()) or ["**/*"],
            "antiPattern": self.ed_anti.toPlainText().strip(),
            "preferredPattern": self.ed_preferred.toPlainText().strip(),
            "verifyCmd": self.ed_verify.text().strip(),
            "hookPattern": self.ed_hook.text().strip(),
            "sortOrder": int(self.sp_sort.value()),
            "enabled": self.chk_enabled.isChecked(),
            "source": self._source,
        }
        if self._rule_id is not None:
            data["id"] = self._rule_id
        return data

    @property
    def rule_id(self) -> Optional[int]:
        return self._rule_id


class LessonDialog(QDialog):
    """⚡ 记一条踩坑：调用快模型提炼为规则草稿，成功后自动打开规则编辑框确认。"""

    def __init__(self, parent: QWidget, module: Any, project_id: int) -> None:
        super().__init__(parent)
        self.module = module
        self.project_id = project_id
        self.draft: Optional[Dict[str, Any]] = None
        self._busy = False

        self.setWindowTitle("⚡ 记一条踩坑")
        self.resize(600, 320)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 16, 18, 16)
        outer.setSpacing(10)
        outer.addWidget(
            muted_label(
                "用 1–2 句话描述刚踩到的坑（例如：AI 在达梦 SQL 里又写了 GROUP_CONCAT），"
                "系统会调用快模型自动提炼为结构化原子规则卡片，确认后入库。"
            )
        )
        self.ed_text = QPlainTextEdit()
        self.ed_text.setPlaceholderText("例如：AI 在达梦 SQL 里又写了 GROUP_CONCAT，导致报表查询报错，应该用 LISTAGG")
        self.ed_text.setMinimumHeight(96)
        outer.addWidget(self.ed_text, 1)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        btn_cancel = QPushButton("取消")
        btn_cancel.clicked.connect(self.reject)
        self.btn_extract = primary_button("AI 提炼为规则卡片")
        self.btn_extract.clicked.connect(self._extract)
        buttons.addWidget(btn_cancel)
        buttons.addWidget(self.btn_extract)
        outer.addLayout(buttons)

    def _extract(self) -> None:
        if self._busy:
            return
        text = self.ed_text.toPlainText().strip()
        if not text:
            QMessageBox.warning(self, "提示", "请用 1–2 句话描述踩到的坑")
            return
        self._busy = True
        self.btn_extract.setEnabled(False)
        self.btn_extract.setText("正在提炼…")
        run_worker(
            self,
            lambda: self.module.engine.extract_lesson(self.project_id, text),
            self._on_draft,
            self._on_error,
        )

    def _on_draft(self, draft: Dict[str, Any]) -> None:
        self._busy = False
        self.draft = draft
        self.accept()

    def _on_error(self, exc: BaseException) -> None:
        self._busy = False
        self.btn_extract.setEnabled(True)
        self.btn_extract.setText("AI 提炼为规则卡片")
        QMessageBox.critical(self, "提炼失败", error_text(exc))
