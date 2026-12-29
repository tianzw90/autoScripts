"""规则工坊：左侧原子规则卡片 + 右侧多方言编译预览 / Diff / 写入仓库。"""

from __future__ import annotations

import html
from typing import Any, Dict, List, Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSplitter,
    QStackedWidget,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from niuma.modules.forge.compiler import (
    attach_existing_content,
    compile_rules,
    write_compiled_files,
)
from niuma.modules.forge.constants import (
    ALL_TARGETS,
    COMPILE_TARGET_LABELS,
    ENFORCEMENT_LABELS,
    RULE_CATEGORIES,
    RULE_CATEGORY_LABELS,
)
from niuma.modules.forge.views.common import (
    CodeView,
    DiffView,
    clear_layout,
    danger_button,
    error_text,
    make_card,
    muted_label,
    primary_button,
    run_worker,
    tag_label,
    wrap_label,
)
from niuma.modules.forge.views.doctor_dialog import DoctorDialog
from niuma.modules.forge.views.rule_dialogs import LessonDialog, RuleEditDialog, RuleTransferDialog
from niuma.ui.theme import (
    BORDER,
    FIELD,
    GOLD,
    GREEN,
    RED,
    SURFACE,
    TEXT,
    TEXT_MUTED,
)


class _BudgetBar(QWidget):
    """根目录 AGENTS.md 行数预算进度条。"""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        row = QHBoxLayout()
        row.addWidget(muted_label("根目录 AGENTS.md 行数预算", wrap=False))
        row.addStretch(1)
        self.lbl_value = QLabel("0 / 120 行")
        row.addWidget(self.lbl_value)
        layout.addLayout(row)
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setRange(0, 120)
        self.bar.setValue(0)
        layout.addWidget(self.bar)
        self.set_values(0, 120, False)

    def set_values(self, current: int, budget: int, over: bool) -> None:
        budget = max(1, int(budget))
        self.bar.setRange(0, budget)
        self.bar.setValue(min(int(current), budget))
        self.lbl_value.setText(f"{current} / {budget} 行" + ("（超出）" if over else ""))
        color = RED if over else (GOLD if current > budget * 0.85 else GREEN)
        self.bar.setStyleSheet(
            f"QProgressBar::chunk {{ background-color: {color}; border-radius: 5px; }}"
        )
        self.lbl_value.setStyleSheet(f"font-weight: 700; color: {color};")


class RuleStudioPage(QWidget):
    """规则工坊页面。"""

    def __init__(self, module: Any, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.module = module
        self._workers: List[Any] = []
        self._rules: List[Dict[str, Any]] = []
        self._preview: Optional[Dict[str, Any]] = None
        self._active_file = ""
        self._target_checks: Dict[str, QCheckBox] = {}
        self._build_ui()
        self.module.current_project_changed.connect(self._on_project_changed)
        self.module.projects_changed.connect(self._on_projects_changed)

    # ------------------------------------------------------------------
    # 界面
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self.stack = QStackedWidget()
        outer.addWidget(self.stack)

        # 空状态
        empty_page = QWidget()
        empty_layout = QVBoxLayout(empty_page)
        empty_layout.setContentsMargins(0, 0, 0, 0)
        empty_card, empty_card_layout = make_card((16, 40, 16, 40), 12)
        empty_lbl = QLabel("请先在「本地仓库总览」中绑定并选择一个项目")
        empty_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty_lbl.setObjectName("muted")
        empty_card_layout.addWidget(empty_lbl)
        btn_go = primary_button("去绑定本地仓库")
        btn_go.clicked.connect(lambda: self.module.show_page("project_hub"))
        empty_card_layout.addWidget(btn_go, 0, Qt.AlignmentFlag.AlignHCenter)
        empty_layout.addWidget(empty_card)
        empty_layout.addStretch(1)
        self.stack.addWidget(empty_page)

        # 内容页
        content = QWidget()
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(10)

        header = QHBoxLayout()
        header.setSpacing(8)
        title_box = QVBoxLayout()
        title_box.setSpacing(2)
        title = QLabel("规则工坊")
        title.setStyleSheet("font-size: 15pt; font-weight: 700;")
        title_box.addWidget(title)
        self.lbl_project = muted_label("")
        title_box.addWidget(self.lbl_project)
        header.addLayout(title_box, 1)
        btn_refresh = QPushButton("刷新")
        btn_refresh.clicked.connect(self._refresh_all)
        header.addWidget(btn_refresh, 0, Qt.AlignmentFlag.AlignBottom)
        content_layout.addLayout(header)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)
        splitter.addWidget(self._build_left_panel())
        splitter.addWidget(self._build_right_panel())
        splitter.setStretchFactor(0, 45)
        splitter.setStretchFactor(1, 55)
        splitter.setSizes([480, 580])
        content_layout.addWidget(splitter, 1)
        self.stack.addWidget(content)

    def _build_left_panel(self) -> QWidget:
        card, layout = make_card((14, 12, 14, 12), 8)
        self.budget_bar = _BudgetBar()
        layout.addWidget(self.budget_bar)

        self.lbl_budget_warn = wrap_label("")
        self.lbl_budget_warn.setVisible(False)
        layout.addWidget(self.lbl_budget_warn)

        buttons = QHBoxLayout()
        buttons.setSpacing(6)
        self.btn_add_rule = primary_button("新增规则")
        self.btn_add_rule.clicked.connect(self._open_create_rule)
        btn_lesson = QPushButton("⚡ 记一条踩坑")
        btn_lesson.clicked.connect(self._open_lesson)
        btn_doctor = QPushButton("🩺 规则体检")
        btn_doctor.clicked.connect(self._open_doctor)
        self.cb_filter = QComboBox()
        self.cb_filter.addItem("全部分类", "all")
        for value, label in RULE_CATEGORIES:
            self.cb_filter.addItem(label, value)
        self.cb_filter.setFixedWidth(120)
        self.cb_filter.currentIndexChanged.connect(lambda _i: self._render_rules())
        buttons.addWidget(self.btn_add_rule)
        buttons.addWidget(btn_lesson)
        buttons.addWidget(btn_doctor)
        buttons.addStretch(1)
        buttons.addWidget(self.cb_filter)
        layout.addLayout(buttons)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        host = QWidget()
        self._rules_layout = QVBoxLayout(host)
        self._rules_layout.setContentsMargins(0, 0, 4, 0)
        self._rules_layout.setSpacing(8)
        scroll.setWidget(host)
        layout.addWidget(scroll, 1)
        return card

    def _build_right_panel(self) -> QWidget:
        card, layout = make_card((14, 12, 14, 12), 8)

        targets_row = QHBoxLayout()
        targets_row.setSpacing(12)
        for target in ALL_TARGETS:
            chk = QCheckBox(COMPILE_TARGET_LABELS[target])
            chk.setChecked(target in ("agents_md", "claude_md", "cursor_mdc"))
            chk.toggled.connect(lambda _c: self._refresh_preview())
            self._target_checks[target] = chk
            targets_row.addWidget(chk)
        targets_row.addStretch(1)
        self.chk_local_only = QCheckBox("仅本地生效（写入 .git/info/exclude）")
        self.chk_local_only.setChecked(True)
        targets_row.addWidget(self.chk_local_only)
        layout.addLayout(targets_row)

        self._warnings_layout = QVBoxLayout()
        self._warnings_layout.setSpacing(4)
        layout.addLayout(self._warnings_layout)

        self.lbl_preview_empty = muted_label("请至少勾选一个编译输出目标")
        self.lbl_preview_empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.lbl_preview_empty)

        self.tabs_files = QTabWidget()
        self.tabs_files.currentChanged.connect(self._on_tab_changed)
        layout.addWidget(self.tabs_files, 1)

        divider = QFrame()
        divider.setObjectName("divider")
        divider.setFrameShape(QFrame.Shape.HLine)
        layout.addWidget(divider)

        bottom = QHBoxLayout()
        bottom.addWidget(
            muted_label("写入前请确认 Diff 预览；开启「仅本地生效」时生成文件不会出现在 git 变更中")
        )
        bottom.addStretch(1)
        self.btn_write = primary_button("写入本地仓库")
        self.btn_write.clicked.connect(self._write_compiled)
        bottom.addWidget(self.btn_write)
        layout.addLayout(bottom)
        return card

    # ------------------------------------------------------------------
    # 项目联动
    # ------------------------------------------------------------------
    def on_show(self) -> None:
        self._on_project_changed()

    def _on_project_changed(self, *_args: Any) -> None:
        project = self.module.current_project()
        if project is None:
            self.stack.setCurrentIndex(0)
            self._rules = []
            self._preview = None
            return
        self.stack.setCurrentIndex(1)
        self.lbl_project.setText(
            f"项目：{project['name']}（{project['projectCode']}） · 维护原子规则卡片，实时预览多方言编译产物与 Diff 后一键写入仓库"
        )
        self.chk_local_only.setChecked(bool(project.get("localOnlyDefault", True)))
        self._active_file = ""
        self._load_rules()
        self._refresh_preview()

    def _on_projects_changed(self) -> None:
        # 当前项目信息（如重新扫描后的预算 / 路径）可能已更新
        project = self.module.current_project()
        if project is not None:
            self._refresh_preview()

    def _refresh_all(self) -> None:
        if self.module.current_project() is None:
            return
        self._load_rules()
        self._refresh_preview()

    def _load_rules(self) -> None:
        project = self.module.current_project()
        if project is None:
            self._rules = []
            self._render_rules()
            return
        try:
            self._rules = self.module.store.list_rules(project["id"])
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "加载失败", error_text(exc))
            return
        self._render_rules()

    # ------------------------------------------------------------------
    # 规则卡片渲染
    # ------------------------------------------------------------------
    def _render_rules(self) -> None:
        clear_layout(self._rules_layout)
        category = self.cb_filter.currentData() or "all"
        filtered = (
            self._rules if category == "all" else [r for r in self._rules if r.get("category") == category]
        )
        if not filtered:
            empty = muted_label("暂无规则卡片，点击「新增规则」或「记一条踩坑」开始沉淀")
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self._rules_layout.addWidget(empty)
        else:
            for rule in filtered:
                self._rules_layout.addWidget(self._make_rule_card(rule))
        self._rules_layout.addStretch(1)

    def _make_rule_card(self, rule: Dict[str, Any]) -> QFrame:
        enabled = bool(rule.get("enabled"))
        frame = QFrame()
        bg = "#04295C" if enabled else FIELD
        frame.setStyleSheet(
            f"QFrame {{ background-color: {bg}; border: 1px solid {BORDER}; border-radius: 8px; }}"
            " QLabel { border: none; background: transparent; }"
        )
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(6)

        top = QHBoxLayout()
        top.setSpacing(6)
        title = wrap_label(rule.get("title", ""), bold=True, color=TEXT if enabled else TEXT_MUTED)
        top.addWidget(title, 1)

        chk_enabled = QCheckBox("启用")
        chk_enabled.setChecked(enabled)
        chk_enabled.toggled.connect(lambda checked, r=rule: self._toggle_enabled(r, checked))
        btn_transfer = QPushButton("复制/迁移")
        btn_transfer.clicked.connect(lambda _=False, r=rule: self._open_transfer_rule(r))
        btn_edit = QPushButton("编辑")
        btn_edit.clicked.connect(lambda _=False, r=rule: self._open_edit_rule(r))
        btn_delete = danger_button("删除")
        btn_delete.clicked.connect(lambda _=False, r=rule: self._remove_rule(r))
        top.addWidget(chk_enabled, 0, Qt.AlignmentFlag.AlignTop)
        top.addWidget(btn_transfer, 0, Qt.AlignmentFlag.AlignTop)
        top.addWidget(btn_edit, 0, Qt.AlignmentFlag.AlignTop)
        top.addWidget(btn_delete, 0, Qt.AlignmentFlag.AlignTop)
        layout.addLayout(top)

        tags = QHBoxLayout()
        tags.setSpacing(5)
        tags.addWidget(tag_label(rule.get("severity", "must"), rule.get("severity", "must")))
        tags.addWidget(tag_label(RULE_CATEGORY_LABELS.get(rule.get("category", ""), rule.get("category", "")), "muted"))
        if rule.get("enforcement") != "prompt":
            tags.addWidget(tag_label(ENFORCEMENT_LABELS.get(rule.get("enforcement", ""), rule.get("enforcement", "")), "should"))
        tags.addWidget(tag_label(rule.get("source", "manual"), "info"))
        key_label = QLabel(rule.get("ruleKey", ""))
        key_label.setStyleSheet(f"color: {TEXT_MUTED}; font-family: Consolas; font-size: 8.5pt;")
        tags.addWidget(key_label)
        tags.addStretch(1)
        layout.addLayout(tags)

        if rule.get("antiPattern"):
            anti = QLabel(
                f"<span style='color:#FFB4A8;font-weight:600'>禁止：</span>{html.escape(rule['antiPattern'])}"
            )
            anti.setWordWrap(True)
            layout.addWidget(anti)
        preferred = QLabel(
            f"<span style='color:#37D6A0;font-weight:600'>推荐：</span>{html.escape(rule.get('preferredPattern', ''))}"
        )
        preferred.setWordWrap(True)
        layout.addWidget(preferred)
        globs_row = QHBoxLayout()
        globs_row.setSpacing(5)
        for glob in rule.get("scopeGlobs") or []:
            g_label = tag_label(glob, "muted")
            g_label.setStyleSheet(g_label.styleSheet() + " font-family: Consolas;")
            globs_row.addWidget(g_label)
        globs_row.addStretch(1)
        layout.addLayout(globs_row)
        return frame

    def _toggle_enabled(self, rule: Dict[str, Any], checked: bool) -> None:
        try:
            self.module.store.upsert_rule(
                {"id": rule["id"], "projectId": rule["projectId"], "enabled": checked}
            )
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "保存失败", error_text(exc))
        self._load_rules()
        self._refresh_preview()

    # ------------------------------------------------------------------
    # 编译预览
    # ------------------------------------------------------------------
    def _selected_targets(self) -> List[str]:
        return [t for t in ALL_TARGETS if self._target_checks[t].isChecked()]

    def _refresh_preview(self) -> None:
        project = self.module.current_project()
        if project is None:
            return
        targets = self._selected_targets()
        try:
            output = compile_rules(project, self._rules, targets)
            files = attach_existing_content(project["rootPath"], output["files"])
            self._preview = {**output, "files": files}
        except Exception as exc:  # noqa: BLE001
            self._preview = None
            QMessageBox.critical(self, "编译预览失败", error_text(exc))
            return

        self.budget_bar.set_values(output["rootLineCount"], output["budget"], output["overBudget"])
        if output["overBudget"]:
            self.lbl_budget_warn.setText(
                f"根目录 AGENTS.md 超出 {output['budget']} 行预算，已自动降级溢出到子目录 AGENTS.md，请精简规则或提高预算。"
            )
            self.lbl_budget_warn.setStyleSheet(f"color: {RED};")
            self.lbl_budget_warn.setVisible(True)
        elif output["movedRuleKeys"]:
            self.lbl_budget_warn.setText(
                f"已自动将 {len(output['movedRuleKeys'])} 条低优先级规则溢出到 docs/AGENTS.md，根目录保持精简。"
            )
            self.lbl_budget_warn.setStyleSheet(f"color: {GOLD};")
            self.lbl_budget_warn.setVisible(True)
        else:
            self.lbl_budget_warn.setVisible(False)

        clear_layout(self._warnings_layout)
        for warning in output["warnings"]:
            self._warnings_layout.addWidget(wrap_label(warning, color=GOLD))

        self._render_preview_tabs(files, targets)

    def _render_preview_tabs(self, files: List[Dict[str, Any]], targets: List[str]) -> None:
        self.tabs_files.blockSignals(True)
        while self.tabs_files.count():
            page = self.tabs_files.widget(0)
            self.tabs_files.removeTab(0)
            if page is not None:
                page.setParent(None)
                page.deleteLater()
        if not files:
            if not targets:
                self.lbl_preview_empty.setText("请至少勾选一个编译输出目标")
            else:
                self.lbl_preview_empty.setText("暂无可预览的编译产物")
            self.lbl_preview_empty.setVisible(True)
            self.tabs_files.setVisible(False)
            self.btn_write.setEnabled(False)
            self.tabs_files.blockSignals(False)
            return
        self.lbl_preview_empty.setVisible(False)
        self.tabs_files.setVisible(True)
        active_index = 0
        for idx, file in enumerate(files):
            page = self._make_preview_page(file)
            self.tabs_files.addTab(page, file["relativePath"])
            if file["relativePath"] == self._active_file:
                active_index = idx
        self.tabs_files.setCurrentIndex(active_index)
        self._active_file = files[active_index]["relativePath"]
        self.btn_write.setEnabled(True)
        self.tabs_files.blockSignals(False)

    def _make_preview_page(self, file: Dict[str, Any]) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 8, 0, 0)
        layout.setSpacing(6)

        meta = QHBoxLayout()
        meta.setSpacing(8)
        exists = bool(file.get("existsOnDisk"))
        meta.addWidget(
            tag_label("文件已存在，写入将覆盖" if exists else "新文件", "should" if exists else "success")
        )
        meta.addWidget(muted_label(f"{file.get('lineCount', 0)} 行", wrap=False))
        target_label = QLabel(str(file.get("target", "")))
        target_label.setStyleSheet(f"color: {TEXT_MUTED}; font-family: Consolas; font-size: 8.5pt;")
        meta.addWidget(target_label)
        meta.addStretch(1)

        group = QButtonGroup(page)
        rb_preview = QRadioButton("编译预览")
        rb_diff = QRadioButton("与磁盘 Diff")
        group.addButton(rb_preview)
        group.addButton(rb_diff)
        rb_preview.setChecked(True)
        meta.addWidget(rb_preview)
        meta.addWidget(rb_diff)
        layout.addLayout(meta)

        stack = QStackedWidget()
        code_view = CodeView()
        code_view.set_code(file.get("content", ""))
        diff_view = DiffView()
        diff_view.set_diff(file.get("previousContent"), file.get("content", ""))
        stack.addWidget(code_view)
        stack.addWidget(diff_view)
        rb_preview.toggled.connect(lambda checked: stack.setCurrentIndex(0) if checked else None)
        rb_diff.toggled.connect(lambda checked: stack.setCurrentIndex(1) if checked else None)
        layout.addWidget(stack, 1)
        return page

    def _on_tab_changed(self, index: int) -> None:
        if not self._preview:
            return
        files = self._preview.get("files") or []
        if 0 <= index < len(files):
            self._active_file = files[index]["relativePath"]

    # ------------------------------------------------------------------
    # 规则增删改
    # ------------------------------------------------------------------
    def _save_rule_payload(self, payload: Dict[str, Any]) -> bool:
        try:
            self.module.store.upsert_rule(payload)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "保存失败", error_text(exc))
            return False
        self.module.notify("SUCCESS", "规则已保存")
        self._load_rules()
        self._refresh_preview()
        return True

    def _open_create_rule(self) -> None:
        project = self.module.current_project()
        if project is None:
            return
        dialog = RuleEditDialog(self, project["id"], rule=None, draft=None, project_name=project["name"])
        if dialog.exec() == RuleEditDialog.DialogCode.Accepted:
            self._save_rule_payload(dialog.payload())

    def _open_edit_rule(self, rule: Dict[str, Any]) -> None:
        project = self.module.current_project()
        if project is None:
            return
        dialog = RuleEditDialog(self, project["id"], rule=rule, draft=None, project_name=project["name"])
        if dialog.exec() == RuleEditDialog.DialogCode.Accepted:
            self._save_rule_payload(dialog.payload())

    def _open_transfer_rule(self, rule: Dict[str, Any]) -> None:
        try:
            projects = self.module.store.list_projects()
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "加载失败", error_text(exc))
            return
        source_id = int(rule["projectId"])
        if not any(int(p["id"]) != source_id for p in projects):
            QMessageBox.information(
                self, "提示", "暂无其他已绑定项目，请先在「本地仓库总览」中绑定目标项目"
            )
            return
        dialog = RuleTransferDialog(self, self.module.store, rule, projects)
        if dialog.exec() != RuleTransferDialog.DialogCode.Accepted:
            return
        target_id = dialog.target_project_id
        if target_id is None:
            return
        mode = dialog.mode
        try:
            self.module.store.transfer_rule(
                rule["id"], target_id, mode=mode, overwrite=dialog.overwrite
            )
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "操作失败", error_text(exc))
            return
        target = next((p for p in projects if int(p["id"]) == target_id), None)
        target_name = target["name"] if target else str(target_id)
        action = "迁移" if mode == "move" else "复制"
        self.module.notify(
            "SUCCESS", f"已{action}规则「{rule.get('title', '')}」到项目「{target_name}」"
        )
        self._load_rules()
        self._refresh_preview()

    def _open_lesson(self) -> None:
        project = self.module.current_project()
        if project is None:
            return
        lesson_dialog = LessonDialog(self, self.module, project["id"])
        if lesson_dialog.exec() != LessonDialog.DialogCode.Accepted or not lesson_dialog.draft:
            return
        self.module.notify("SUCCESS", "已提炼为规则草稿，请确认后保存")
        edit_dialog = RuleEditDialog(
            self, project["id"], rule=None, draft=lesson_dialog.draft, project_name=project["name"]
        )
        if edit_dialog.exec() == RuleEditDialog.DialogCode.Accepted:
            self._save_rule_payload(edit_dialog.payload())

    def _remove_rule(self, rule: Dict[str, Any]) -> None:
        answer = QMessageBox.question(
            self,
            "删除确认",
            f"确定删除规则「{rule.get('title', '')}」吗？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            self.module.store.delete_rule(rule["id"])
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "删除失败", error_text(exc))
            return
        self.module.notify("SUCCESS", "已删除")
        self._load_rules()
        self._refresh_preview()

    def _open_doctor(self) -> None:
        project = self.module.current_project()
        if project is None:
            return
        DoctorDialog(self, self.module, project["id"]).exec()
        self._load_rules()
        self._refresh_preview()

    # ------------------------------------------------------------------
    # 写入仓库
    # ------------------------------------------------------------------
    def _write_compiled(self) -> None:
        project = self.module.current_project()
        if project is None:
            return
        targets = self._selected_targets()
        if not targets:
            QMessageBox.warning(self, "提示", "请至少勾选一个编译输出目标")
            return
        count = len((self._preview or {}).get("files") or [])
        if count == 0:
            QMessageBox.warning(self, "提示", "当前没有可写入的编译产物")
            return
        local_only = self.chk_local_only.isChecked()
        message = f"将把 {count} 个编译产物写入仓库「{project['rootPath']}」"
        if local_only:
            message += "，并维护 .git/info/exclude 受管区块实现仅本地生效"
        message += "。是否继续？"
        answer = QMessageBox.question(
            self,
            "写入确认",
            message,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return

        self.btn_write.setEnabled(False)
        self.btn_write.setText("正在写入…")
        project_id = project["id"]
        store = self.module.store

        def _task() -> Dict[str, Any]:
            current_project = store.get_project(project_id)
            if current_project is None:
                raise ValueError("项目不存在")
            rules = store.list_rules(project_id)
            output = compile_rules(current_project, rules, targets)
            return write_compiled_files(current_project["rootPath"], output, local_only)

        run_worker(self, _task, self._on_written, self._on_write_error)

    def _on_write_error(self, exc: BaseException) -> None:
        self.btn_write.setEnabled(True)
        self.btn_write.setText("写入本地仓库")
        QMessageBox.critical(self, "写入失败", error_text(exc))

    def _on_written(self, result: Dict[str, Any]) -> None:
        self.btn_write.setEnabled(True)
        self.btn_write.setText("写入本地仓库")
        message = f"已写入 {len(result.get('writtenPaths') or [])} 个文件"
        if result.get("excludedUpdated"):
            message += "，并已更新 .git/info/exclude"
        self.module.notify("SUCCESS", message)
        for warning in result.get("warnings") or []:
            self.module.notify("WARNING", warning)
        self._refresh_preview()
