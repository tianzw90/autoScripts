"""规则体检对话框：健康分、行数 / Token 统计与问题列表（可选 AI 深度冲突诊断）。"""

from __future__ import annotations

from typing import Any, Dict, Optional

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

from niuma.modules.forge.doctor import run_doctor
from niuma.modules.forge.views.common import (
    ISSUE_TYPE_LABELS,
    LEVEL_KINDS,
    LEVEL_LABELS,
    clear_layout,
    error_text,
    make_card,
    muted_label,
    run_worker,
    section_title,
    tag_label,
    wrap_label,
)
from niuma.ui.theme import GOLD, GREEN, RED, TEXT_MUTED


class DoctorDialog(QDialog):
    """规则体检报告。"""

    def __init__(self, parent: QWidget, module: Any, project_id: int) -> None:
        super().__init__(parent)
        self.module = module
        self.project_id = project_id
        self.report: Optional[Dict[str, Any]] = None
        self._loading = False

        self.setWindowTitle("规则体检报告")
        self.resize(800, 640)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 16, 18, 16)
        outer.setSpacing(12)

        top = QHBoxLayout()
        self.chk_ai = QCheckBox("AI 深度冲突诊断（使用强模型检查语义矛盾）")
        self.chk_ai.toggled.connect(self._on_ai_toggled)
        self.btn_run = QPushButton("重新体检")
        self.btn_run.clicked.connect(self.run)
        top.addWidget(self.chk_ai)
        top.addStretch()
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
    def _on_ai_toggled(self, checked: bool) -> None:
        if checked and not self._loading:
            self.run()

    def _set_loading(self, loading: bool, text: str = "") -> None:
        self._loading = loading
        self.lbl_loading.setText(text)
        self.lbl_loading.setVisible(loading)
        if not loading:
            self.btn_run.setEnabled(True)

    def run(self) -> None:
        if self._loading:
            return
        project = self.module.store.get_project(self.project_id)
        if project is None:
            QMessageBox.warning(self, "提示", "请先在上方选择一个项目")
            return
        rules = self.module.store.list_rules(self.project_id)
        with_ai = self.chk_ai.isChecked()
        self.btn_run.setEnabled(False)
        self._set_loading(True, "正在调用强模型做深度冲突诊断，请稍候…" if with_ai else "正在本地体检…")
        gateway = self.module.gateway
        run_worker(
            self,
            lambda: run_doctor(project, rules, gateway, with_ai),
            self._on_report,
            self._on_error,
        )

    def _on_error(self, exc: BaseException) -> None:
        self._set_loading(False)
        QMessageBox.critical(self, "体检失败", error_text(exc))

    def _on_report(self, report: Dict[str, Any]) -> None:
        self._set_loading(False)
        self.report = report
        try:
            self.module.store.insert_audit(
                self.project_id, report["score"], report["rootLineCount"], report["issues"]
            )
        except Exception:
            pass
        self._render(report)
        self.module.refresh_projects()
        self.module.notify("INFO", f"规则体检完成：健康分 {report['score']}，问题 {len(report['issues'])} 条。")

    def _render(self, report: Dict[str, Any]) -> None:
        score = int(report.get("score", 100))
        color = GREEN if score >= 85 else (GOLD if score >= 60 else RED)
        self.lbl_score.setText(str(score))
        self.lbl_score.setStyleSheet(f"font-size: 30pt; font-weight: 700; color: {color};")
        self.lbl_root_lines.setText(f"{report.get('rootLineCount', 0)} 行")
        self.lbl_tokens.setText(str(report.get("estimatedTokens", 0)))
        issues = report.get("issues") or []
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
