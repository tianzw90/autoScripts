"""任务装配台：选择 / 导入已定稿业务规范 → 融合仓库规则装配研发级两步走执行提示词。"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import (
    QButtonGroup,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from niuma.modules.forge.constants import SCENARIO_LABELS, STATUS_LABELS
from niuma.modules.forge.views.common import (
    MarkdownView,
    clear_layout,
    copy_to_clipboard,
    error_text,
    make_card,
    muted_label,
    primary_button,
    run_worker,
    section_title,
    tag_label,
    wrap_label,
)
from niuma.ui.theme import GOLD_HI


class TaskAssemblerPage(QWidget):
    """任务装配台页面。"""

    def __init__(self, module: Any, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.module = module
        self._workers: List[Any] = []
        self._specs: List[Dict[str, Any]] = []
        self._selected: Optional[Dict[str, Any]] = None
        self._dev_prompt = ""
        self._source_mode = "local"
        self._busy = False
        self._build_ui()
        self.module.current_project_changed.connect(self._on_project_changed)
        self.module.projects_changed.connect(self._on_project_changed)
        self._on_project_changed()
        self._render_selected()

    # ------------------------------------------------------------------
    # 界面
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(10)

        header = QVBoxLayout()
        header.setSpacing(2)
        title = QLabel("任务装配台")
        title.setStyleSheet("font-size: 15pt; font-weight: 700;")
        header.addWidget(title)
        header.addWidget(
            muted_label(
                "选择已确认的业务规范单，融合目标仓库的 AGENTS.md 规则、标杆文件与验证命令，装配研发级两步走执行提示词"
            )
        )
        outer.addLayout(header)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)
        splitter.addWidget(self._build_left_column())
        splitter.addWidget(self._build_right_panel())
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([430, 640])
        outer.addWidget(splitter, 1)

    def _build_left_column(self) -> QWidget:
        left = QWidget()
        layout = QVBoxLayout(left)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        # 来源卡片
        source_card, source_layout = make_card((14, 12, 14, 12), 8)
        source_layout.addWidget(section_title("1. 选择业务规范来源"))
        mode_row = QHBoxLayout()
        mode_row.setSpacing(6)
        self._mode_group = QButtonGroup(self)
        self._mode_group.setExclusive(True)
        self._mode_buttons: Dict[str, QPushButton] = {}
        for mode, label in (("local", "本地历史"), ("token", "交接口令"), ("file", "交接文件")):
            btn = QPushButton(label)
            btn.setObjectName("segmentButton")
            btn.setCheckable(True)
            btn.clicked.connect(lambda _=False, m=mode: self._set_source_mode(m))
            self._mode_group.addButton(btn)
            self._mode_buttons[mode] = btn
            mode_row.addWidget(btn)
        mode_row.addStretch(1)
        source_layout.addLayout(mode_row)

        self._source_stack = QStackedWidget()

        # local
        local_page = QWidget()
        local_layout = QVBoxLayout(local_page)
        local_layout.setContentsMargins(0, 0, 0, 0)
        local_layout.setSpacing(6)
        self.cb_specs = QComboBox()
        self.cb_specs.currentIndexChanged.connect(self._on_combo_changed)
        local_layout.addWidget(self.cb_specs)
        self.lbl_no_confirmed = muted_label("暂无已定稿的规范单，请先到「业务模式 → 转译工坊」完成定稿")
        local_layout.addWidget(self.lbl_no_confirmed)
        self._source_stack.addWidget(local_page)

        # token
        token_page = QWidget()
        token_layout = QVBoxLayout(token_page)
        token_layout.setContentsMargins(0, 0, 0, 0)
        token_layout.setSpacing(6)
        self.ed_token = QPlainTextEdit()
        self.ed_token.setPlaceholderText("粘贴 CFSPEC1:<gzip+base64> 单行交接口令")
        self.ed_token.setFixedHeight(88)
        token_layout.addWidget(self.ed_token)
        self.btn_import_token = primary_button("导入口令")
        self.btn_import_token.clicked.connect(self._import_token)
        token_layout.addWidget(self.btn_import_token, 0, Qt.AlignmentFlag.AlignLeft)
        self._source_stack.addWidget(token_page)

        # file
        file_page = QWidget()
        file_layout = QVBoxLayout(file_page)
        file_layout.setContentsMargins(0, 0, 0, 0)
        file_layout.setSpacing(6)
        file_layout.addWidget(muted_label("选择业务方发来的 .cfspec.json 交接文件"))
        self.btn_import_file = QPushButton("选择 .cfspec.json 文件")
        self.btn_import_file.clicked.connect(self._import_file)
        file_layout.addWidget(self.btn_import_file, 0, Qt.AlignmentFlag.AlignLeft)
        self._source_stack.addWidget(file_page)

        source_layout.addWidget(self._source_stack)
        layout.addWidget(source_card)

        # 已选规范单卡片
        self.card_selected, self._selected_layout = make_card((14, 12, 14, 12), 6)
        layout.addWidget(self.card_selected)

        # 目标仓库卡片
        target_card, target_layout = make_card((14, 12, 14, 12), 6)
        target_layout.addWidget(section_title("2. 目标本地仓库"))
        self.lbl_target_name = wrap_label("", bold=True)
        self.lbl_target_path = muted_label("")
        self.lbl_target_path.setStyleSheet("font-family: Consolas; font-size: 8.5pt;")
        self.lbl_target_info = muted_label("")
        self.lbl_target_empty = muted_label("尚未选择项目，请在页面顶部项目下拉框中选择一个已绑定的本地仓库")
        self.btn_assemble = primary_button("装配研发执行提示词")
        self.btn_assemble.clicked.connect(self._assemble)
        target_layout.addWidget(self.lbl_target_name)
        target_layout.addWidget(self.lbl_target_path)
        target_layout.addWidget(self.lbl_target_info)
        target_layout.addWidget(self.lbl_target_empty)
        target_layout.addWidget(self.btn_assemble)
        layout.addWidget(target_card)
        layout.addStretch(1)

        self._mode_buttons["local"].setChecked(True)
        self._source_stack.setCurrentIndex(0)
        return left

    def _build_right_panel(self) -> QWidget:
        card, layout = make_card((14, 12, 14, 12), 8)
        header = QHBoxLayout()
        header.setSpacing(8)
        header.addWidget(wrap_label("研发级两步走执行提示词", bold=True))
        header.addStretch(1)
        self.btn_copy = QPushButton("一键复制喂给 AI")
        self.btn_copy.clicked.connect(self._copy_prompt)
        self.btn_write = primary_button("写入仓库 .contextforge/tasks/REQ-xxx.md")
        self.btn_write.clicked.connect(self._write_task)
        header.addWidget(self.btn_copy)
        header.addWidget(self.btn_write)
        layout.addLayout(header)

        self._result_stack = QStackedWidget()
        empty_label = muted_label("选择规范单与目标仓库后，点击「装配研发执行提示词」")
        empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._result_stack.addWidget(empty_label)
        loading_label = muted_label("正在融合仓库规则与 Delta Spec，装配执行提示词…")
        loading_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._result_stack.addWidget(loading_label)
        self.view_prompt = MarkdownView()
        self._result_stack.addWidget(self.view_prompt)
        layout.addWidget(self._result_stack, 1)
        return card

    # ------------------------------------------------------------------
    # 生命周期与数据刷新
    # ------------------------------------------------------------------
    def on_show(self) -> None:
        self.reload_specs()
        self._on_project_changed()
        self._render_selected()

    def reload_specs(self, select_by_id: bool = True) -> None:
        try:
            rows = self.module.store.list_spec_summaries()
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "加载失败", error_text(exc))
            return
        self._specs = rows
        confirmed = [r for r in rows if r.get("status") == "confirmed"]
        with QSignalBlocker(self.cb_specs):
            self.cb_specs.clear()
            self.cb_specs.addItem("选择一条已确认定稿的业务规范单", None)
            for row in confirmed:
                self.cb_specs.addItem(f"{row['specNo']} · {row['title']}", row["id"])
            self.cb_specs.setEnabled(bool(confirmed))
            if select_by_id and self._selected is not None:
                idx = self.cb_specs.findData(self._selected["id"])
                self.cb_specs.setCurrentIndex(idx if idx >= 0 else 0)
            else:
                self.cb_specs.setCurrentIndex(0)
        self.lbl_no_confirmed.setVisible(not confirmed)

    def _set_source_mode(self, mode: str) -> None:
        self._source_mode = mode
        self._mode_buttons[mode].setChecked(True)
        self._source_stack.setCurrentIndex({"local": 0, "token": 1, "file": 2}.get(mode, 0))

    def _on_combo_changed(self, index: int) -> None:
        spec_id = self.cb_specs.itemData(index) if index >= 0 else None
        if spec_id is None:
            self._selected = None
            self._dev_prompt = ""
            self.view_prompt.clear()
            self._result_stack.setCurrentIndex(0)
            self._render_selected()
            return
        self._select_local_spec(int(spec_id))

    def _select_local_spec(self, spec_id: int) -> None:
        try:
            self._selected = self.module.store.get_spec(spec_id)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "加载失败", error_text(exc))
            return
        self._dev_prompt = ""
        self.view_prompt.clear()
        self._result_stack.setCurrentIndex(0)
        self._render_selected()

    def select_spec(self, spec_id: int) -> None:
        """从转译工坊 / 历史规范单跳转过来时预选规范单。"""
        self._set_source_mode("local")
        self.reload_specs(select_by_id=False)
        idx = self.cb_specs.findData(spec_id)
        with QSignalBlocker(self.cb_specs):
            if idx >= 0:
                self.cb_specs.setCurrentIndex(idx)
        self._select_local_spec(spec_id)

    def _render_selected(self) -> None:
        clear_layout(self._selected_layout)
        spec = self._selected
        if spec is None:
            self.card_selected.setVisible(False)
        else:
            self.card_selected.setVisible(True)
            self._selected_layout.addWidget(section_title("已选规范单"))
            spec_no_label = QLabel(spec.get("specNo", ""))
            spec_no_label.setStyleSheet(f"color: {GOLD_HI}; font-family: Consolas; font-weight: 700;")
            spec_no_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            self._selected_layout.addWidget(spec_no_label)
            self._selected_layout.addWidget(wrap_label(spec.get("title", ""), bold=True))
            tags = QHBoxLayout()
            tags.setSpacing(5)
            status = spec.get("status", "")
            tags.addWidget(
                tag_label(
                    STATUS_LABELS.get(status, status),
                    "success" if status == "confirmed" else "should",
                )
            )
            scenario = spec.get("scenario", "")
            tags.addWidget(tag_label(SCENARIO_LABELS.get(scenario, scenario), "info"))
            tags.addStretch(1)
            self._selected_layout.addLayout(tags)
            delta = spec.get("deltaSpec") or {}
            if delta.get("summary"):
                self._selected_layout.addWidget(muted_label(str(delta["summary"])))
            modules = delta.get("targetModules") or []
            if modules:
                self._selected_layout.addWidget(muted_label("涉及模块：" + "、".join(modules)))
            self._selected_layout.addWidget(
                muted_label(
                    f"验收标准 {len(delta.get('acceptanceCriteria') or [])} 条 · "
                    f"明确不改动 {len(delta.get('explicitNonGoals') or [])} 条"
                )
            )
        self._update_buttons()

    def _on_project_changed(self, *_args: Any) -> None:
        project = self.module.current_project()
        if project is not None:
            self.lbl_target_name.setText(project["name"])
            self.lbl_target_path.setText(project["rootPath"])
            self.lbl_target_info.setText(
                f"已启用规则将随提示词一起装配 · 验证命令 {len(project.get('verifyCmds') or [])} 条 · "
                f"标杆文件 {len(project.get('goldenFiles') or [])} 个"
            )
            for widget in (self.lbl_target_name, self.lbl_target_path, self.lbl_target_info):
                widget.setVisible(True)
            self.lbl_target_empty.setVisible(False)
        else:
            for widget in (self.lbl_target_name, self.lbl_target_path, self.lbl_target_info):
                widget.setVisible(False)
            self.lbl_target_empty.setVisible(True)
        self._update_buttons()

    def _update_buttons(self) -> None:
        has_prompt = bool(self._dev_prompt)
        self.btn_copy.setEnabled(has_prompt)
        self.btn_write.setEnabled(has_prompt)
        spec_no = self._selected.get("specNo", "REQ-xxx") if self._selected else "REQ-xxx"
        self.btn_write.setText(f"写入仓库 .contextforge/tasks/{spec_no}.md")
        can_assemble = self._selected is not None and self.module.current_project() is not None
        self.btn_assemble.setEnabled(can_assemble and not self._busy)

    # ------------------------------------------------------------------
    # 导入
    # ------------------------------------------------------------------
    def _import_token(self) -> None:
        if self._busy:
            return
        text = self.ed_token.toPlainText().strip()
        if not text:
            QMessageBox.warning(self, "提示", "请粘贴 CFSPEC1: 开头的交接口令")
            return
        self._busy = True
        self.btn_import_token.setEnabled(False)
        self.btn_import_token.setText("正在导入…")
        run_worker(
            self,
            lambda: self.module.engine.import_transfer("token", text),
            lambda spec: self._on_imported(spec, "已导入口令"),
            self._on_import_error,
        )

    def _import_file(self) -> None:
        if self._busy:
            return
        path, _ = QFileDialog.getOpenFileName(
            self, "选择 .cfspec.json 交接文件", "", "ContextForge Spec (*.json);;所有文件 (*.*)"
        )
        if not path:
            return
        self._busy = True
        self.btn_import_file.setEnabled(False)
        self.btn_import_file.setText("正在导入…")
        run_worker(
            self,
            lambda: self.module.engine.import_transfer("file", path),
            lambda spec: self._on_imported(spec, "已导入交接文件"),
            self._on_import_error,
        )

    def _finish_import_busy(self) -> None:
        self._busy = False
        self.btn_import_token.setEnabled(True)
        self.btn_import_token.setText("导入口令")
        self.btn_import_file.setEnabled(True)
        self.btn_import_file.setText("选择 .cfspec.json 文件")
        self._update_buttons()

    def _on_import_error(self, exc: BaseException) -> None:
        self._finish_import_busy()
        QMessageBox.warning(self, "导入失败", error_text(exc))

    def _on_imported(self, spec: Dict[str, Any], prefix: str) -> None:
        self._finish_import_busy()
        self._selected = spec
        self._dev_prompt = ""
        self.view_prompt.clear()
        self._result_stack.setCurrentIndex(0)
        self.ed_token.clear()
        with QSignalBlocker(self.cb_specs):
            if self.cb_specs.count() > 0:
                self.cb_specs.setCurrentIndex(0)
        self.module.notify("SUCCESS", f"{prefix}：{spec.get('specNo', '')}")
        self.reload_specs(select_by_id=False)
        with QSignalBlocker(self.cb_specs):
            if self.cb_specs.count() > 0:
                self.cb_specs.setCurrentIndex(0)
        self._render_selected()

    # ------------------------------------------------------------------
    # 装配与写出
    # ------------------------------------------------------------------
    def _assemble(self) -> None:
        spec = self._selected
        project = self.module.current_project()
        if spec is None:
            QMessageBox.warning(self, "提示", "请先选择或导入一条业务规范单")
            return
        if project is None:
            QMessageBox.warning(self, "提示", "请先在顶部选择目标项目（或在「本地仓库总览」绑定仓库）")
            return
        if self._busy:
            return
        self._busy = True
        self._update_buttons()
        self.btn_assemble.setText("正在装配…")
        self._result_stack.setCurrentIndex(1)
        spec_id = spec["id"]
        project_id = project["id"]
        run_worker(
            self,
            lambda: self.module.engine.assemble_dev_prompt(spec_id, project_id),
            self._on_assembled,
            self._on_assemble_error,
        )

    def _finish_assemble_busy(self) -> None:
        self._busy = False
        self.btn_assemble.setText("装配研发执行提示词")
        self._update_buttons()

    def _on_assemble_error(self, exc: BaseException) -> None:
        self._finish_assemble_busy()
        self._result_stack.setCurrentIndex(2 if self._dev_prompt else 0)
        QMessageBox.warning(self, "装配失败", error_text(exc))

    def _on_assembled(self, result: Dict[str, Any]) -> None:
        self._finish_assemble_busy()
        self._dev_prompt = result.get("devPromptMd", "")
        self.view_prompt.set_content(self._dev_prompt)
        self._result_stack.setCurrentIndex(2)
        self._update_buttons()
        self.module.notify("SUCCESS", "研发执行提示词装配完成")

    def _copy_prompt(self) -> None:
        if not self._dev_prompt:
            return
        copy_to_clipboard(self._dev_prompt)
        self.module.notify("SUCCESS", "研发执行提示词已复制，可直接喂给 AI")

    def _write_task(self) -> None:
        spec = self._selected
        project = self.module.current_project()
        if spec is None or project is None or not self._dev_prompt or self._busy:
            return
        self._busy = True
        self.btn_write.setEnabled(False)
        self.btn_write.setText("正在写入…")
        spec_id = spec["id"]
        project_id = project["id"]
        run_worker(
            self,
            lambda: self.module.engine.write_task_file(spec_id, project_id),
            self._on_task_written,
            self._on_task_error,
        )

    def _on_task_error(self, exc: BaseException) -> None:
        self._busy = False
        self._update_buttons()
        QMessageBox.critical(self, "写入失败", error_text(exc))

    def _on_task_written(self, path: str) -> None:
        self._busy = False
        self._update_buttons()
        self.module.notify("SUCCESS", f"已写入任务单：{path}")
