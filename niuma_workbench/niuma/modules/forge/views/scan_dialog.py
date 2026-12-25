"""绑定 / 重新扫描本地仓库对话框。"""

from __future__ import annotations

import os
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from niuma.modules.forge.scanner import scan_repository
from niuma.modules.forge.views.common import (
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
from niuma.ui.theme import GOLD


def guess_code(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (name or "").strip().lower()).strip("-")
    return s or "project"


def _iso_now() -> str:
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


class ProjectScanDialog(QDialog):
    """两步式：选择本地目录 → 查看扫描结果并保存。"""

    def __init__(self, parent: QWidget, module: Any, project: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(parent)
        self.module = module
        self.editing_id: Optional[int] = project["id"] if project else None
        self.report: Optional[Dict[str, Any]] = None
        self.result_project: Optional[Dict[str, Any]] = None
        self._busy = False
        self._verify_rows: List[Dict[str, Any]] = []
        self._golden_items: List[Dict[str, Any]] = []
        self._draft_items: List[Dict[str, Any]] = []

        self.setWindowTitle("重新扫描仓库" if project else "绑定本地仓库")
        self.resize(900, 720)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 16, 18, 16)
        outer.setSpacing(10)

        self.stack = QStackedWidget()
        self.stack.addWidget(self._build_pick_page())
        self.stack.addWidget(self._build_report_page())
        outer.addWidget(self.stack, 1)

        if project:
            self.ed_root.setText(project.get("rootPath", ""))
            self.ed_name.setText(project.get("name", ""))
            self.ed_code.setText(project.get("projectCode", ""))
            self.sp_budget.setValue(int(project.get("rootLineBudget", 120)))
            self.chk_local_only.setChecked(bool(project.get("localOnlyDefault", True)))

    # ------------------------------------------------------------------
    # 第一步：选择目录
    # ------------------------------------------------------------------
    def _build_pick_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        layout.addWidget(section_title("1. 选择本地代码仓库目录"))
        row = QHBoxLayout()
        self.ed_root = QLineEdit()
        self.ed_root.setPlaceholderText("输入或选择本地目录，例如 D:\\work\\my-project")
        self.ed_root.setClearButtonEnabled(True)
        self.btn_pick = QPushButton("选择目录")
        self.btn_pick.clicked.connect(self._pick_dir)
        row.addWidget(self.ed_root, 1)
        row.addWidget(self.btn_pick)
        layout.addLayout(row)
        layout.addWidget(muted_label("扫描完全在本地进行，仅读取构建元数据与依赖声明，不上传源代码正文。"))

        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(4)
        grid.addWidget(wrap_label("项目名称", bold=True), 0, 0)
        grid.addWidget(wrap_label("项目编码（用于 MCP 工具定位）", bold=True), 0, 1)
        self.ed_name = QLineEdit()
        self.ed_name.setPlaceholderText("例如：供应链履约系统")
        self.ed_code = QLineEdit()
        self.ed_code.setPlaceholderText("自动生成，例如 supply-chain")
        grid.addWidget(self.ed_name, 1, 0)
        grid.addWidget(self.ed_code, 1, 1)
        layout.addLayout(grid)
        layout.addStretch(1)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        btn_cancel = QPushButton("取消")
        btn_cancel.clicked.connect(self.reject)
        self.btn_scan = primary_button("开始扫描")
        self.btn_scan.clicked.connect(self._run_scan)
        buttons.addWidget(btn_cancel)
        buttons.addWidget(self.btn_scan)
        layout.addLayout(buttons)
        return page

    def _pick_dir(self) -> None:
        start = self.ed_root.text().strip() or os.path.expanduser("~")
        directory = QFileDialog.getExistingDirectory(self, "选择本地代码仓库目录", start)
        if not directory:
            return
        self.ed_root.setText(directory)
        if not self.ed_name.text().strip() or self.editing_id is None:
            parts = [p for p in re.split(r"[\\/]", directory) if p]
            base = parts[-1] if parts else "project"
            if not self.ed_name.text().strip():
                self.ed_name.setText(base)
            self.ed_code.setText(guess_code(self.ed_name.text()))

    def _run_scan(self) -> None:
        if self._busy:
            return
        root = self.ed_root.text().strip()
        if not root:
            QMessageBox.warning(self, "提示", "请先选择本地仓库目录")
            return
        self._set_busy(True, "正在扫描…")
        run_worker(self, lambda: scan_repository(root), self._on_scan, self._on_scan_error)

    def _set_busy(self, busy: bool, scan_text: str = "开始扫描") -> None:
        self._busy = busy
        self.btn_scan.setEnabled(not busy)
        self.btn_scan.setText(scan_text)
        self.btn_save.setEnabled(not busy)

    def _on_scan_error(self, exc: BaseException) -> None:
        self._set_busy(False)
        QMessageBox.critical(self, "扫描失败", error_text(exc))

    def _on_scan(self, report: Dict[str, Any]) -> None:
        self._set_busy(False)
        self.report = report
        if not self.ed_name.text().strip():
            parts = [p for p in re.split(r"[\\/]", report["rootPath"]) if p]
            self.ed_name.setText(parts[-1] if parts else "project")
        if not self.ed_code.text().strip():
            self.ed_code.setText(guess_code(self.ed_name.text()))
        self._populate_report(report)
        self.stack.setCurrentIndex(1)

    # ------------------------------------------------------------------
    # 第二步：扫描报告
    # ------------------------------------------------------------------
    def _build_report_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        host = QWidget()
        self._report_layout = QVBoxLayout(host)
        self._report_layout.setContentsMargins(0, 0, 6, 0)
        self._report_layout.setSpacing(10)

        self._warn_layout = QVBoxLayout()
        self._warn_layout.setSpacing(4)
        self._report_layout.addLayout(self._warn_layout)

        # 技术栈
        tech_card, tech_layout = make_card((12, 10, 12, 10), 8)
        self.lbl_tech_title = section_title("识别到的技术栈")
        tech_layout.addWidget(self.lbl_tech_title)
        tech_layout.addLayout(self._make_tag_row_placeholder("_tech_tags_layout"))
        self.lbl_found_dirs = muted_label("")
        tech_layout.addWidget(self.lbl_found_dirs)
        self._report_layout.addWidget(tech_card)

        # 验证命令
        verify_card, verify_layout = make_card((12, 10, 12, 10), 8)
        verify_header = QHBoxLayout()
        self.lbl_verify_title = section_title("构建与验证命令")
        verify_header.addWidget(self.lbl_verify_title)
        verify_header.addStretch(1)
        btn_add_verify = QPushButton("添加命令")
        btn_add_verify.clicked.connect(lambda: self._add_verify_row())
        verify_header.addWidget(btn_add_verify)
        verify_layout.addLayout(verify_header)
        self._verify_layout = QVBoxLayout()
        self._verify_layout.setSpacing(6)
        self.lbl_verify_empty = muted_label("未识别到验证命令，可点击「添加命令」手动补充")
        self._verify_layout.addWidget(self.lbl_verify_empty)
        verify_layout.addLayout(self._verify_layout)
        self._report_layout.addWidget(verify_card)

        # 标杆文件
        golden_card, golden_layout = make_card((12, 10, 12, 10), 8)
        golden_layout.addWidget(section_title("标杆示范文件候选（勾选确认为 golden_files）"))
        self._golden_layout = QVBoxLayout()
        self._golden_layout.setSpacing(4)
        self.lbl_golden_empty = muted_label("未找到 50–300 行的合适候选文件")
        self._golden_layout.addWidget(self.lbl_golden_empty)
        golden_layout.addLayout(self._golden_layout)
        self._report_layout.addWidget(golden_card)

        # 规则草稿
        draft_card, draft_layout = make_card((12, 10, 12, 10), 8)
        draft_layout.addWidget(section_title("冷启动原子规则草稿（勾选后保存入库）"))
        self._draft_layout = QVBoxLayout()
        self._draft_layout.setSpacing(6)
        draft_layout.addLayout(self._draft_layout)
        self._report_layout.addWidget(draft_card)

        # 预算与仅本地生效
        options_row = QHBoxLayout()
        options_row.setSpacing(24)
        budget_box = QVBoxLayout()
        budget_box.setSpacing(4)
        budget_box.addWidget(wrap_label("根目录 AGENTS.md 行数预算", bold=True))
        self.sp_budget = QSpinBox()
        self.sp_budget.setRange(30, 500)
        self.sp_budget.setSingleStep(10)
        self.sp_budget.setValue(120)
        budget_box.addWidget(self.sp_budget)
        options_row.addLayout(budget_box)
        self.chk_local_only = QCheckBox("默认开启「仅本地生效」（写入 .git/info/exclude）")
        self.chk_local_only.setChecked(True)
        options_row.addWidget(self.chk_local_only, 0, Qt.AlignmentFlag.AlignBottom)
        options_row.addStretch(1)
        self._report_layout.addLayout(options_row)
        self._report_layout.addStretch(1)

        scroll.setWidget(host)
        layout.addWidget(scroll, 1)

        buttons = QHBoxLayout()
        btn_back = QPushButton("返回修改路径")
        btn_back.clicked.connect(lambda: self.stack.setCurrentIndex(0))
        btn_cancel = QPushButton("取消")
        btn_cancel.clicked.connect(self.reject)
        self.btn_save = primary_button("保存更新" if self.editing_id else "保存项目")
        self.btn_save.clicked.connect(self._save)
        buttons.addWidget(btn_back)
        buttons.addStretch(1)
        buttons.addWidget(btn_cancel)
        buttons.addWidget(self.btn_save)
        layout.addLayout(buttons)
        return page

    def _make_tag_row_placeholder(self, attr_name: str) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(6)
        setattr(self, attr_name, row)
        return row

    def _populate_report(self, report: Dict[str, Any]) -> None:
        # 警告
        clear_layout(self._warn_layout)
        for warning in report.get("warnings") or []:
            self._warn_layout.addWidget(wrap_label(f"⚠ {warning}", color=GOLD))

        # 技术栈
        structure = report["structure"]
        self.lbl_tech_title.setText(f"识别到的技术栈（{structure.get('fileCount', 0)} 个文件）")
        clear_layout(self._tech_tags_layout)
        stack = report["techStack"]
        tags = [
            *(stack.get("languages") or []),
            *(stack.get("frameworks") or []),
            *(stack.get("databases") or []),
            *(stack.get("buildTools") or []),
        ]
        if tags:
            for tag in tags:
                self._tech_tags_layout.addWidget(tag_label(tag, "info"))
        else:
            self._tech_tags_layout.addWidget(muted_label("未识别到技术栈"))
        self._tech_tags_layout.addStretch(1)
        found_dirs = structure.get("foundDirs") or []
        self.lbl_found_dirs.setText(f"关键目录：{'、'.join(found_dirs)}" if found_dirs else "")
        self.lbl_found_dirs.setVisible(bool(found_dirs))

        # 验证命令
        for row in list(self._verify_rows):
            self._remove_verify_row(row, refresh=False)
        for cmd in report.get("verifyCmds") or []:
            self._add_verify_row(cmd.get("label", ""), cmd.get("command", ""), cmd.get("scope", "all"))

        # 标杆文件
        for item in self._golden_items:
            item["checkbox"].setParent(None)
            item["checkbox"].deleteLater()
        self._golden_items = []
        golden_files = report.get("goldenFiles") or []
        self.lbl_golden_empty.setVisible(not golden_files)
        for idx, golden in enumerate(golden_files):
            chk = QCheckBox(f"{golden['path']}    {golden['purpose']}")
            chk.setChecked(idx < 4)
            self._golden_layout.addWidget(chk)
            self._golden_items.append({"checkbox": chk, "path": golden["path"], "purpose": golden["purpose"]})

        # 规则草稿
        clear_layout(self._draft_layout)
        self._draft_items = []
        for draft in report.get("draftRules") or []:
            chk = QCheckBox(
                f"[{draft['ruleKey']}] {draft['title']}    （{draft['severity']} · {draft['category']}）\n"
                f"禁止：{draft.get('antiPattern', '')}\n"
                f"推荐：{draft.get('preferredPattern', '')}"
            )
            chk.setChecked(True)
            self._draft_layout.addWidget(chk)
            self._draft_items.append({"checkbox": chk, "draft": draft})

    def _add_verify_row(self, label: str = "", command: str = "", scope: str = "all") -> None:
        row_widget = QWidget()
        row = QHBoxLayout(row_widget)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        ed_label = QLineEdit(label)
        ed_label.setPlaceholderText("标签")
        ed_label.setFixedWidth(150)
        ed_command = QLineEdit(command)
        ed_command.setPlaceholderText("命令")
        cb_scope = QComboBox()
        for value, text in (("backend", "后端"), ("frontend", "前端"), ("all", "全部")):
            cb_scope.addItem(text, value)
        idx = cb_scope.findData(scope)
        if idx >= 0:
            cb_scope.setCurrentIndex(idx)
        cb_scope.setFixedWidth(92)
        btn_del = QPushButton("删除")
        btn_del.setFixedWidth(60)
        row.addWidget(ed_label)
        row.addWidget(ed_command, 1)
        row.addWidget(cb_scope)
        row.addWidget(btn_del)
        row_data = {
            "widget": row_widget,
            "label": ed_label,
            "command": ed_command,
            "scope": cb_scope,
        }
        btn_del.clicked.connect(lambda _=False, data=row_data: self._remove_verify_row(data))
        self._verify_rows.append(row_data)
        self._verify_layout.addWidget(row_widget)
        self.lbl_verify_empty.setVisible(False)
        self.lbl_verify_title.setText(f"构建与验证命令（{len(self._verify_rows)}）")

    def _remove_verify_row(self, row_data: Dict[str, Any], refresh: bool = True) -> None:
        if row_data in self._verify_rows:
            self._verify_rows.remove(row_data)
        widget = row_data.get("widget")
        if widget is not None:
            widget.setParent(None)
            widget.deleteLater()
        if refresh:
            self.lbl_verify_empty.setVisible(not self._verify_rows)
            self.lbl_verify_title.setText(f"构建与验证命令（{len(self._verify_rows)}）")

    # ------------------------------------------------------------------
    # 保存
    # ------------------------------------------------------------------
    def _save(self) -> None:
        if self._busy:
            return
        name = self.ed_name.text().strip()
        if not name:
            QMessageBox.warning(self, "提示", "请填写项目名称")
            return
        if self.report is None and self.editing_id is None:
            QMessageBox.warning(self, "提示", "请先完成扫描")
            return

        report = self.report
        if report:
            ts = report["techStack"]
            tech_stack = {
                "languages": list(ts.get("languages") or []),
                "frameworks": list(ts.get("frameworks") or []),
                "databases": list(ts.get("databases") or []),
                "buildTools": list(ts.get("buildTools") or []),
            }
        else:
            tech_stack = {"languages": [], "frameworks": [], "databases": [], "buildTools": []}
        verify_cmds = []
        for row in self._verify_rows:
            label = row["label"].text().strip()
            command = row["command"].text().strip()
            if label and command:
                verify_cmds.append({"label": label, "command": command, "scope": row["scope"].currentData()})
        golden_files = [
            {"path": item["path"], "purpose": item["purpose"]}
            for item in self._golden_items
            if item["checkbox"].isChecked()
        ]
        payload: Dict[str, Any] = {
            "name": name,
            "rootPath": self.ed_root.text().strip(),
            "projectCode": self.ed_code.text().strip() or None,
            "techStack": tech_stack,
            "verifyCmds": verify_cmds,
            "goldenFiles": golden_files,
            "rootLineBudget": int(self.sp_budget.value()),
            "localOnlyDefault": self.chk_local_only.isChecked(),
            "lastScannedAt": _iso_now(),
        }
        if self.editing_id is not None:
            payload["id"] = self.editing_id
        drafts = [item["draft"] for item in self._draft_items if item["checkbox"].isChecked()]
        store = self.module.store

        def _task() -> Dict[str, Any]:
            project = store.save_project(payload)
            for draft in drafts:
                store.upsert_rule(
                    {
                        "projectId": project["id"],
                        "ruleKey": draft["ruleKey"],
                        "title": draft["title"],
                        "category": draft["category"],
                        "scopeGlobs": list(draft["scopeGlobs"]),
                        "severity": draft["severity"],
                        "enforcement": draft["enforcement"],
                        "antiPattern": draft.get("antiPattern", ""),
                        "preferredPattern": draft.get("preferredPattern", ""),
                        "verifyCmd": draft.get("verifyCmd", ""),
                        "hookPattern": draft.get("hookPattern", ""),
                        "source": draft.get("source", "scan"),
                        "enabled": True,
                        "sortOrder": draft.get("sortOrder", 100),
                    }
                )
            return {"project": project, "ruleCount": len(drafts)}

        self._set_busy(True, "正在保存…")
        run_worker(self, _task, self._on_saved, self._on_save_error)

    def _on_save_error(self, exc: BaseException) -> None:
        self._set_busy(False)
        QMessageBox.critical(self, "保存失败", error_text(exc))

    def _on_saved(self, result: Dict[str, Any]) -> None:
        self._set_busy(False)
        project = result["project"]
        count = result["ruleCount"]
        message = f"已保存项目「{project['name']}」"
        if count > 0:
            message += f"，并写入 {count} 条规则草稿"
        self.module.notify("SUCCESS", message)
        self.result_project = project
        self.accept()
