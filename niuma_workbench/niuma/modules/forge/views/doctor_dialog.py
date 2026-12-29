"""规则体检对话框：健康分、行数 / Token 统计与问题列表（可选 AI 深度冲突诊断）。"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from niuma.modules.forge.doctor import apply_rule_fixes, run_ai_rule_fix, run_doctor
from niuma.modules.forge.views.common import (
    ISSUE_TYPE_LABELS,
    LEVEL_KINDS,
    LEVEL_LABELS,
    DiffView,
    clear_layout,
    error_text,
    make_card,
    muted_label,
    primary_button,
    run_worker,
    section_title,
    tag_label,
    wrap_label,
)
from niuma.ui.theme import GOLD, GREEN, RED, TEXT_MUTED

FIXABLE_ISSUE_TYPES = ("conflict", "duplicate_rule")


class RuleFixDialog(QDialog):
    """AI 自动修复方案预览：按字段展示旧值 / 新值差异，确认后写回规则库。"""

    FIELD_LABELS = {
        "title": "规则标题",
        "antiPattern": "禁止项 / 反例",
        "preferredPattern": "推荐做法与参考路径",
        "scopeGlobs": "生效路径通配符",
        "verifyCmd": "专项验收命令",
        "hookPattern": "Hook 拦截规则",
    }

    def __init__(self, parent: QWidget, plan: Dict[str, Any]) -> None:
        super().__init__(parent)
        self.plan = plan
        self._checks: List[Any] = []
        self.setWindowTitle("AI 自动修复方案")
        self.resize(760, 640)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 16, 18, 16)
        outer.setSpacing(10)
        self.lbl_summary = muted_label(str(plan.get("summary") or "以下为 AI 生成的规则修订方案，请确认后应用。"))
        outer.addWidget(self.lbl_summary)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        host = QWidget()
        host_layout = QVBoxLayout(host)
        host_layout.setContentsMargins(0, 0, 4, 0)
        host_layout.setSpacing(8)
        for fix in plan.get("fixes") or []:
            host_layout.addWidget(self._make_fix_card(fix))
        host_layout.addStretch(1)
        scroll.setWidget(host)
        outer.addWidget(scroll, 1)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        btn_cancel = QPushButton("取消")
        btn_cancel.clicked.connect(self.reject)
        self.btn_apply = primary_button("应用修复")
        self.btn_apply.clicked.connect(self._on_apply)
        buttons.addWidget(btn_cancel)
        buttons.addWidget(self.btn_apply)
        outer.addLayout(buttons)
        self._sync_apply_text()

    @staticmethod
    def _field_text(value: Any) -> str:
        if isinstance(value, (list, tuple)):
            return "\n".join(str(v) for v in value)
        return "" if value is None else str(value)

    def _make_fix_card(self, fix: Dict[str, Any]) -> QFrame:
        card, layout = make_card((12, 10, 12, 10), 6)
        chk = QCheckBox(f"{fix.get('title') or fix.get('ruleKey', '')}（{fix.get('ruleKey', '')}）")
        chk.setChecked(True)
        chk.setStyleSheet("font-weight: 600;")
        chk.toggled.connect(lambda _c: self._sync_apply_text())
        self._checks.append((chk, fix))
        layout.addWidget(chk)
        if fix.get("reason"):
            layout.addWidget(wrap_label(f"修改原因：{fix['reason']}", color=GOLD))
        before = fix.get("before") or {}
        changes = fix.get("changes") or {}
        for field, new_value in changes.items():
            layout.addWidget(section_title(f"字段：{self.FIELD_LABELS.get(field, field)}"))
            old_text = self._field_text(before.get(field))
            new_text = self._field_text(new_value)
            diff_view = DiffView()
            diff_view.set_diff(old_text, new_text)
            line_count = max(len(old_text.splitlines()), len(new_text.splitlines()))
            diff_view.setFixedHeight(min(220, max(64, 20 * (line_count + 2))))
            layout.addWidget(diff_view)
        return card

    def checked_fixes(self) -> List[Dict[str, Any]]:
        return [fix for chk, fix in self._checks if chk.isChecked()]

    def _sync_apply_text(self) -> None:
        count = len(self.checked_fixes())
        self.btn_apply.setText(f"应用修复（{count} 条）" if count else "应用修复")
        self.btn_apply.setEnabled(count > 0)

    def _on_apply(self) -> None:
        if not self.checked_fixes():
            QMessageBox.warning(self, "提示", "请至少勾选一条修复")
            return
        self.accept()


class DoctorDialog(QDialog):
    """规则体检报告。"""

    def __init__(self, parent: QWidget, module: Any, project_id: int) -> None:
        super().__init__(parent)
        self.module = module
        self.project_id = project_id
        self.report: Optional[Dict[str, Any]] = None
        self._loading = False
        self._fixing = False
        self._fixable_issues: List[Dict[str, Any]] = []

        self.setWindowTitle("规则体检报告")
        self.resize(800, 640)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 16, 18, 16)
        outer.setSpacing(12)

        top = QHBoxLayout()
        self.chk_ai = QCheckBox("AI 深度冲突诊断（使用强模型检查语义矛盾）")
        self.chk_ai.toggled.connect(self._on_ai_toggled)
        self.btn_fix = primary_button("自动修复")
        self.btn_fix.setToolTip("调用强模型为冲突 / 重复规则生成修订方案，确认后自动写回规则库")
        self.btn_fix.clicked.connect(self._auto_fix)
        self.btn_fix.setEnabled(False)
        self.btn_run = QPushButton("重新体检")
        self.btn_run.clicked.connect(self.run)
        top.addWidget(self.chk_ai)
        top.addStretch()
        top.addWidget(self.btn_fix)
        top.addWidget(self.btn_run)
        outer.addLayout(top)

        self.lbl_loading = muted_label("")
        self.lbl_loading.setVisible(False)
        outer.addWidget(self.lbl_loading)

        # 概览卡片
        summary_card, summary_layout = make_card((16, 14, 16, 14), 12)
        row = QHBoxLayout()
        row.setSpacing(24)
        score_box = QVBoxLayout()
        self.lbl_score = QLabel("—")
        self.lbl_score.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_score.setStyleSheet(f"font-size: 30pt; font-weight: 700; color: {GOLD};")
        score_box.addWidget(self.lbl_score)
        score_caption = muted_label("健康分", wrap=False)
        score_caption.setAlignment(Qt.AlignmentFlag.AlignCenter)
        score_box.addWidget(score_caption)
        row.addLayout(score_box)

        stats = QGridLayout()
        stats.setHorizontalSpacing(28)
        stats.setVerticalSpacing(4)
        self.lbl_root_lines = QLabel("—")
        self.lbl_tokens = QLabel("—")
        self.lbl_issue_count = QLabel("—")
        for col, (caption, value_label) in enumerate(
            [
                ("根目录行数", self.lbl_root_lines),
                ("估算 Token", self.lbl_tokens),
                ("问题数量", self.lbl_issue_count),
            ]
        ):
            stats.addWidget(muted_label(caption, wrap=False), 0, col)
            value_label.setStyleSheet("font-weight: 600;")
            stats.addWidget(value_label, 1, col)
        row.addLayout(stats, 1)
        summary_layout.addLayout(row)
        outer.addWidget(summary_card)

        # 问题列表
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._issues_host = QWidget()
        self._issues_layout = QVBoxLayout(self._issues_host)
        self._issues_layout.setContentsMargins(0, 0, 0, 0)
        self._issues_layout.setSpacing(8)
        self._issues_layout.addStretch(1)
        self.scroll.setWidget(self._issues_host)
        outer.addWidget(self.scroll, 1)

        self.run()

    # ------------------------------------------------------------------
    @staticmethod
    def _is_fixable_issue(issue: Dict[str, Any]) -> bool:
        return (
            issue.get("level") in ("error", "warn")
            and issue.get("type") in FIXABLE_ISSUE_TYPES
        )

    def _sync_buttons(self) -> None:
        busy = self._loading or self._fixing
        self.btn_run.setEnabled(not busy)
        self.btn_fix.setEnabled(not busy and bool(self._fixable_issues))

    def _set_busy(self, message: str) -> None:
        self.lbl_loading.setText(message)
        self.lbl_loading.setVisible(bool(message))
        self._sync_buttons()

    def _on_ai_toggled(self, checked: bool) -> None:
        if checked and not self._loading and not self._fixing:
            self.run()

    def run(self) -> None:
        if self._loading or self._fixing:
            return
        project = self.module.store.get_project(self.project_id)
        if project is None:
            QMessageBox.warning(self, "提示", "请先在上方选择一个项目")
            return
        rules = self.module.store.list_rules(self.project_id)
        with_ai = self.chk_ai.isChecked()
        self._loading = True
        self._set_busy("正在调用强模型做深度冲突诊断，请稍候…" if with_ai else "正在本地体检…")
        gateway = self.module.gateway
        run_worker(
            self,
            lambda: run_doctor(project, rules, gateway, with_ai),
            self._on_report,
            self._on_error,
        )

    def _on_error(self, exc: BaseException) -> None:
        self._loading = False
        self._set_busy("")
        QMessageBox.critical(self, "体检失败", error_text(exc))

    def _on_report(self, report: Dict[str, Any]) -> None:
        self._loading = False
        self.report = report
        try:
            self.module.store.insert_audit(
                self.project_id, report["score"], report["rootLineCount"], report["issues"]
            )
        except Exception:
            pass
        self._render(report)
        self._set_busy("")
        self.module.refresh_projects()
        self.module.notify("INFO", f"规则体检完成：健康分 {report['score']}，问题 {len(report['issues'])} 条。")

    def _auto_fix(self) -> None:
        if self._loading or self._fixing or not self._fixable_issues:
            return
        project = self.module.store.get_project(self.project_id)
        if project is None:
            return
        rules = self.module.store.list_rules(self.project_id)
        issues = list(self._fixable_issues)
        gateway = self.module.gateway
        self._fixing = True
        self._set_busy("正在调用强模型生成自动修复方案，请稍候…")
        run_worker(
            self,
            lambda: run_ai_rule_fix(rules, issues, gateway),
            self._on_fix_plan,
            self._on_fix_error,
        )

    def _on_fix_error(self, exc: BaseException) -> None:
        self._fixing = False
        self._set_busy("")
        QMessageBox.critical(self, "自动修复失败", error_text(exc))

    def _on_fix_plan(self, plan: Dict[str, Any]) -> None:
        self._fixing = False
        self._set_busy("")
        fixes = plan.get("fixes") or []
        if not fixes:
            QMessageBox.information(self, "自动修复", "AI 未生成可应用的修改方案，请根据建议手工调整。")
            return
        dialog = RuleFixDialog(self, plan)
        if dialog.exec() != RuleFixDialog.DialogCode.Accepted:
            return
        selected = dialog.checked_fixes()
        if not selected:
            return
        try:
            count = apply_rule_fixes(self.module.store, selected)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "应用修复失败", error_text(exc))
            return
        self.module.notify("SUCCESS", f"已自动修复 {count} 条规则")
        self.run()

    def _render(self, report: Dict[str, Any]) -> None:
        score = int(report.get("score", 100))
        color = GREEN if score >= 85 else (GOLD if score >= 60 else RED)
        self.lbl_score.setText(str(score))
        self.lbl_score.setStyleSheet(f"font-size: 30pt; font-weight: 700; color: {color};")
        self.lbl_root_lines.setText(f"{report.get('rootLineCount', 0)} 行")
        self.lbl_tokens.setText(str(report.get("estimatedTokens", 0)))
        issues = report.get("issues") or []
        self._fixable_issues = [i for i in issues if self._is_fixable_issue(i)]
        self.lbl_issue_count.setText(f"{len(issues)} 条")

        # 清除除末尾 stretch 外的所有条目
        while self._issues_layout.count() > 1:
            item = self._issues_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        if not issues:
            ok_label = QLabel("未发现规则问题，规则库状态健康。")
            ok_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            ok_label.setStyleSheet(f"color: {GREEN}; font-weight: 600; padding: 24px;")
            self._issues_layout.insertWidget(0, ok_label)
            return

        for issue in issues:
            self._issues_layout.insertWidget(self._issues_layout.count() - 1, self._make_issue_row(issue))

    def _make_issue_row(self, issue: Dict[str, Any]) -> QFrame:
        frame, layout = make_card((12, 10, 12, 10), 6)
        row = QHBoxLayout()
        row.setSpacing(10)
        level = issue.get("level", "info")
        row.addWidget(tag_label(LEVEL_LABELS.get(level, level), LEVEL_KINDS.get(level, "info")), 0, Qt.AlignmentFlag.AlignTop)

        text_box = QVBoxLayout()
        text_box.setSpacing(3)
        line1 = QHBoxLayout()
        line1.setSpacing(8)
        line1.addWidget(wrap_label(str(issue.get("message", "")), bold=True))
        issue_type = str(issue.get("type", ""))
        line1.addWidget(tag_label(ISSUE_TYPE_LABELS.get(issue_type, issue_type), "muted"))
        if issue.get("ruleKey"):
            key_label = QLabel(str(issue["ruleKey"]))
            key_label.setStyleSheet(f"color: {TEXT_MUTED}; font-family: Consolas; font-size: 8.5pt;")
            line1.addWidget(key_label)
        line1.addStretch(1)
        text_box.addLayout(line1)
        text_box.addWidget(muted_label(f"建议：{issue.get('suggestion', '')}"))
        row.addLayout(text_box, 1)
        layout.addLayout(row)
        return frame
