"""业务转译工坊：口语需求 → 边界澄清 → 清单对照 → 定稿导出（四步向导）。"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSplitter,
    QStackedWidget,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from niuma.modules.forge.constants import (
    SCENARIO_DESCRIPTIONS,
    SCENARIO_LABELS,
    SCENARIO_ORDER,
)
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
from niuma.ui.theme import BORDER, DARK_ON_GOLD, GOLD, GOLD_HI, GREEN, SURFACE_ALT, TEXT_MUTED


class _QuestionCard(QFrame):
    """单道澄清选择题：单选 / 多选 + 补充说明 + 待定跳过。"""

    changed = Signal()

    def __init__(self, index: int, question: Dict[str, Any], parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("card")
        self.q = question
        self._undecided = False
        self._option_buttons: Dict[str, Any] = {}

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(8)

        header = QHBoxLayout()
        header.setSpacing(10)
        badge = QLabel(str(index + 1))
        badge.setFixedSize(24, 24)
        badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        badge.setStyleSheet(
            f"QLabel {{ background-color: {GOLD}; color: {DARK_ON_GOLD}; border-radius: 12px; font-weight: 700; }}"
        )
        header.addWidget(badge, 0, Qt.AlignmentFlag.AlignTop)

        title_box = QVBoxLayout()
        title_box.setSpacing(4)
        tag_row = QHBoxLayout()
        tag_row.addWidget(tag_label(str(question.get("category", "通用")), "muted"))
        tag_row.addStretch(1)
        title_box.addLayout(tag_row)
        title_box.addWidget(wrap_label(str(question.get("question", "")), bold=True))
        header.addLayout(title_box, 1)

        self.btn_undecided = QPushButton("待定 / 跳过")
        self.btn_undecided.setCheckable(True)
        self.btn_undecided.toggled.connect(self._on_toggle_undecided)
        header.addWidget(self.btn_undecided, 0, Qt.AlignmentFlag.AlignTop)
        layout.addLayout(header)

        self.body = QWidget()
        body_layout = QVBoxLayout(self.body)
        body_layout.setContentsMargins(0, 0, 0, 0)
        body_layout.setSpacing(6)
        options = question.get("options") or []
        default_key = question.get("defaultSuggestion")
        self._group: Optional[QButtonGroup] = None
        if question.get("multiSelect"):
            for opt in options:
                cb = QCheckBox(f"{opt.get('key', '')}. {opt.get('label', '')}")
                cb.stateChanged.connect(lambda _s: self.changed.emit())
                body_layout.addWidget(cb)
                self._option_buttons[str(opt.get("key", ""))] = cb
        else:
            self._group = QButtonGroup(self)
            self._group.setExclusive(True)
            for opt in options:
                key = str(opt.get("key", ""))
                text = f"{key}. {opt.get('label', '')}"
                if default_key == key:
                    text += "    ★ 推荐"
                rb = QRadioButton(text)
                self._group.addButton(rb)
                rb.toggled.connect(lambda _c: self.changed.emit())
                body_layout.addWidget(rb)
                self._option_buttons[key] = rb
        self.ed_note = QLineEdit()
        self.ed_note.setPlaceholderText("补充说明（可选）：对本题有其他想法可以写在这里")
        self.ed_note.textChanged.connect(lambda _t: self.changed.emit())
        body_layout.addWidget(self.ed_note)
        layout.addWidget(self.body)

        self.lbl_undecided = muted_label("该问题已标记为「待定」，将在规范中显式标注为待业务方确认的事项。")
        self.lbl_undecided.setVisible(False)
        layout.addWidget(self.lbl_undecided)

    def _on_toggle_undecided(self, checked: bool) -> None:
        self._undecided = checked
        if checked:
            if self._group is not None:
                self._group.setExclusive(False)
                for btn in self._option_buttons.values():
                    btn.setChecked(False)
                self._group.setExclusive(True)
            else:
                for btn in self._option_buttons.values():
                    btn.setChecked(False)
            self.body.setVisible(False)
            self.lbl_undecided.setVisible(True)
            self.btn_undecided.setText("已标记待定")
        else:
            self.body.setVisible(True)
            self.lbl_undecided.setVisible(False)
            self.btn_undecided.setText("待定 / 跳过")
        self.changed.emit()

    def is_undecided(self) -> bool:
        return self._undecided

    def picked(self) -> List[str]:
        return [key for key, btn in self._option_buttons.items() if btn.isChecked()]

    def note(self) -> str:
        return self.ed_note.text()

    def apply_default(self) -> bool:
        key = self.q.get("defaultSuggestion")
        if not key or key not in self._option_buttons:
            return False
        if self.btn_undecided.isChecked():
            self.btn_undecided.setChecked(False)
        for opt_key, btn in self._option_buttons.items():
            btn.setChecked(opt_key == key)
        self.changed.emit()
        return True


def render_delta_spec_md(delta: Dict[str, Any]) -> str:
    """把 Delta Spec 结构渲染为 Markdown，用于「原始 vs 补全对照」。"""
    lines: List[str] = []
    if delta.get("summary"):
        lines += ["**变更目标**", "", str(delta["summary"]), ""]
    modules = delta.get("targetModules") or []
    if modules:
        lines += ["**涉及模块**：" + "、".join(f"`{m}`" for m in modules), ""]
    scopes = delta.get("scopeAndFilters") or []
    if scopes:
        lines.append("**系统补全的筛选与生效边界**")
        lines += [f"- {s}" for s in scopes]
        lines.append("")
    changes = delta.get("functionalChanges") or []
    if changes:
        lines.append("**精确改动点**")
        lines.append("")
        for fc in changes:
            lines.append(f"- **{fc.get('item', '')}**")
            for label, key in (
                ("触发", "trigger"),
                ("行为", "behavior"),
                ("状态约束", "stateConstraints"),
                ("异常与幂等", "exceptionAndIdempotency"),
            ):
                if fc.get(key):
                    lines.append(f"  - {label}：{fc[key]}")
        lines.append("")
    writeback = delta.get("dataWriteback") or []
    if writeback:
        lines.append("**数据回写**")
        lines += [f"- {w}" for w in writeback]
        lines.append("")
    non_goals = delta.get("explicitNonGoals") or []
    if non_goals:
        lines.append("**明确保持不变（Non-Goals）**")
        lines += [f"- {g}" for g in non_goals]
        lines.append("")
    mappings = delta.get("glossaryMappings") or []
    if mappings:
        lines += ["**术语代码映射**", "", "| 标准术语 | 系统映射 |", "| --- | --- |"]
        lines += [f"| {m.get('bizTerm', '')} | {m.get('codeMapping', '')} |" for m in mappings]
        lines.append("")
    criteria = delta.get("acceptanceCriteria") or []
    if criteria:
        lines.append("**验收标准**")
        lines += [f"- {c}" for c in criteria]
        lines.append("")
    return "\n".join(lines).strip() or "（暂无补全内容）"


class BizWorkshopPage(QWidget):
    """四步向导：选择场景与输入 → 边界澄清 → 核对与对照 → 定稿导出。"""

    STEP_TITLES = ("选择场景与输入", "边界澄清", "核对与对照", "定稿导出")

    def __init__(self, module: Any, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.module = module
        self._workers: List[Any] = []
        self._loading = False
        self._step = 0
        self._scenario = "feature_mod"
        self._clarify: Optional[Dict[str, Any]] = None
        self._spec_id: Optional[int] = None
        self._question_cards: List[_QuestionCard] = []
        self._spec: Optional[Dict[str, Any]] = None
        self._token = ""

        self._build_ui()
        self.module.current_project_changed.connect(self._update_scope_label)
        self.module.projects_changed.connect(self._update_scope_label)
        self._update_scope_label()
        self._set_step(0)

    # ------------------------------------------------------------------
    # 界面
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(10)

        header = QHBoxLayout()
        header.setSpacing(12)
        title_box = QVBoxLayout()
        title_box.setSpacing(2)
        title = QLabel("业务转译工坊")
        title.setStyleSheet("font-size: 15pt; font-weight: 700;")
        title_box.addWidget(title)
        title_box.addWidget(muted_label("把口语化需求转成无歧义的专业提示词与增量变更规范包"))
        header.addLayout(title_box, 1)
        self.lbl_scope = tag_label("", "info")
        header.addWidget(self.lbl_scope, 0, Qt.AlignmentFlag.AlignTop)
        outer.addLayout(header)

        stepper = QHBoxLayout()
        stepper.setSpacing(8)
        self._step_labels: List[QLabel] = []
        for i, name in enumerate(self.STEP_TITLES):
            lbl = QLabel(f"{i + 1}  {name}")
            lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lbl.setMinimumHeight(30)
            self._step_labels.append(lbl)
            stepper.addWidget(lbl, 1)
        outer.addLayout(stepper)

        self.stack = QStackedWidget()
        self.stack.addWidget(self._build_step_input())
        self.stack.addWidget(self._build_step_clarify())
        self.stack.addWidget(self._build_step_review())
        self.stack.addWidget(self._build_step_done())
        outer.addWidget(self.stack, 1)

    def _build_step_input(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        scenario_card, scenario_layout = make_card((16, 14, 16, 14), 10)
        scenario_layout.addWidget(wrap_label("1. 选择业务场景", bold=True))
        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(10)
        self._scenario_group = QButtonGroup(self)
        self._scenario_group.setExclusive(True)
        self._scenario_frames: Dict[str, QFrame] = {}
        for idx, key in enumerate(SCENARIO_ORDER):
            frame = QFrame()
            frame.setObjectName("scenarioChoice")
            fl = QVBoxLayout(frame)
            fl.setContentsMargins(12, 10, 12, 10)
            fl.setSpacing(4)
            rb = QRadioButton(SCENARIO_LABELS[key])
            rb.setStyleSheet("QRadioButton { font-weight: 600; }")
            rb.toggled.connect(lambda checked, k=key: self._on_scenario_toggled(k, checked))
            self._scenario_group.addButton(rb)
            fl.addWidget(rb)
            fl.addWidget(muted_label(SCENARIO_DESCRIPTIONS[key]))
            fl.addStretch(1)
            grid.addWidget(frame, idx // 2, idx % 2)
            self._scenario_frames[key] = frame
        scenario_layout.addLayout(grid)
        layout.addWidget(scenario_card)

        input_card, input_layout = make_card((16, 14, 16, 14), 8)
        input_header = QHBoxLayout()
        input_header.addWidget(wrap_label("2. 输入口语化需求", bold=True))
        input_header.addStretch(1)
        btn_clip = QPushButton("一键填入剪贴板内容")
        btn_clip.clicked.connect(self._fill_from_clipboard)
        input_header.addWidget(btn_clip)
        input_layout.addLayout(input_header)
        self.ed_raw = QPlainTextEdit()
        self.ed_raw.setPlaceholderText(
            "像平常聊天一样描述你的需求，例如：列表页右上角加个导出按钮，我筛选什么就导出什么，只导出审核通过的，点了要马上有反馈不能重复提交……"
        )
        self.ed_raw.setMinimumHeight(150)
        input_layout.addWidget(self.ed_raw, 1)
        input_layout.addWidget(
            muted_label("系统会先匹配业务术语词典，再通过 3–5 个选择题帮你补全遗漏的边界条件。")
        )
        layout.addWidget(input_card, 1)

        bottom = QHBoxLayout()
        bottom.addStretch(1)
        self.btn_start = primary_button("开始智能诊断")
        self.btn_start.clicked.connect(self._start_clarify)
        bottom.addWidget(self.btn_start)
        layout.addLayout(bottom)

        first_rb = self._scenario_group.buttons()[0]
        first_rb.setChecked(True)
        return page

    def _on_scenario_toggled(self, key: str, checked: bool) -> None:
        if checked:
            self._scenario = key
        for frame_key, frame in self._scenario_frames.items():
            selected = frame_key == self._scenario
            frame.setStyleSheet(
                "QFrame#scenarioChoice {"
                f" background-color: {SURFACE_ALT if selected else '#031F4C'};"
                f" border: {'2px solid ' + GOLD if selected else '1px solid ' + BORDER};"
                " border-radius: 9px; }"
            )

    def _build_step_clarify(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        host = QWidget()
        host_layout = QVBoxLayout(host)
        host_layout.setContentsMargins(0, 0, 6, 0)
        host_layout.setSpacing(10)

        insight_card, insight_layout = make_card((14, 12, 14, 12), 6)
        self._insight_card = insight_card
        self._insight_layout = insight_layout
        insight_card.setVisible(False)
        host_layout.addWidget(insight_card)

        progress_row = QHBoxLayout()
        self.lbl_progress = wrap_label("请确认以下边界", bold=True)
        self.lbl_progress.setWordWrap(False)
        progress_row.addWidget(self.lbl_progress)
        progress_row.addStretch(1)
        btn_defaults = QPushButton("一键应用推荐默认项")
        btn_defaults.clicked.connect(self._apply_defaults)
        progress_row.addWidget(btn_defaults)
        host_layout.addLayout(progress_row)

        self._questions_layout = QVBoxLayout()
        self._questions_layout.setSpacing(8)
        self._questions_layout.addStretch(1)
        host_layout.addLayout(self._questions_layout)
        host_layout.addStretch(1)
        scroll.setWidget(host)
        layout.addWidget(scroll, 1)

        bottom = QHBoxLayout()
        btn_prev = QPushButton("上一步")
        btn_prev.clicked.connect(lambda: self._set_step(0))
        self.btn_compile = primary_button("编译确认清单与规范")
        self.btn_compile.clicked.connect(self._compile_spec)
        bottom.addWidget(btn_prev)
        bottom.addStretch(1)
        bottom.addWidget(self.btn_compile)
        layout.addLayout(bottom)
        return page

    def _build_step_review(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        card, card_layout = make_card((16, 14, 16, 14), 10)
        header = QHBoxLayout()
        header.setSpacing(10)
        title_box = QVBoxLayout()
        title_box.setSpacing(2)
        self.lbl_review_title = QLabel("")
        self.lbl_review_title.setStyleSheet("font-size: 12.5pt; font-weight: 700;")
        title_box.addWidget(self.lbl_review_title)
        self.lbl_review_meta = muted_label("", wrap=False)
        title_box.addWidget(self.lbl_review_meta)
        header.addLayout(title_box, 1)
        btn_copy_biz = QPushButton("一键复制专业提示词")
        btn_copy_biz.clicked.connect(self._copy_biz_prompt)
        self.btn_confirm = primary_button("确认定稿并导出交接包")
        self.btn_confirm.clicked.connect(self._confirm_spec)
        header.addWidget(btn_copy_biz)
        header.addWidget(self.btn_confirm)
        card_layout.addLayout(header)

        self.tabs_review = QTabWidget()
        self.view_checklist = MarkdownView()
        self.tabs_review.addTab(self.view_checklist, "30 秒业务确认清单")

        compare = QWidget()
        compare_layout = QHBoxLayout(compare)
        compare_layout.setContentsMargins(0, 0, 0, 0)
        compare_layout.setSpacing(10)
        splitter = QSplitter(Qt.Orientation.Horizontal)
        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(4)
        left_layout.addWidget(wrap_label("原始口语描述", color=GOLD))
        self.view_raw = MarkdownView(empty_text="（无）")
        left_layout.addWidget(self.view_raw, 1)
        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(4)
        right_layout.addWidget(wrap_label("系统补全后的增量规范", color=GREEN))
        self.view_delta = MarkdownView()
        right_layout.addWidget(self.view_delta, 1)
        splitter.addWidget(left)
        splitter.addWidget(right)
        splitter.setSizes([380, 560])
        compare_layout.addWidget(splitter)
        self.tabs_review.addTab(compare, "原始 vs 补全对照")

        self.view_prompt = MarkdownView()
        self.tabs_review.addTab(self.view_prompt, "专业提示词预览")
        card_layout.addWidget(self.tabs_review, 1)
        layout.addWidget(card, 1)

        bottom = QHBoxLayout()
        btn_back = QPushButton("返回修改澄清答案")
        btn_back.clicked.connect(lambda: self._set_step(1))
        bottom.addWidget(btn_back)
        bottom.addStretch(1)
        bottom.addWidget(muted_label("确认定稿后将生成唯一编号 REQ-YYYYMMDD-NNN，并支持导出交接包", wrap=False))
        layout.addLayout(bottom)
        return page

    def _build_step_done(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        done_card, done_layout = make_card((16, 18, 16, 18), 4)
        lbl_done = QLabel("✓ 已确认定稿")
        lbl_done.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl_done.setStyleSheet(f"color: {GREEN}; font-size: 14pt; font-weight: 700;")
        done_layout.addWidget(lbl_done)
        self.lbl_done_specno = QLabel("")
        self.lbl_done_specno.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_done_specno.setStyleSheet(f"color: {GOLD_HI}; font-family: Consolas; font-size: 20pt; font-weight: 700;")
        self.lbl_done_specno.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        done_layout.addWidget(self.lbl_done_specno)
        self.lbl_done_title = muted_label("")
        self.lbl_done_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        done_layout.addWidget(self.lbl_done_title)
        layout.addWidget(done_card)

        actions = QHBoxLayout()
        actions.setSpacing(10)
        for title_text, desc, button_text, handler in (
            ("① 复制专业提示词", "直接复制业务级专业提示词，可粘贴到任何 AI 工具中使用。", "一键复制", self._copy_biz_prompt),
            ("② 导出 .cfspec.json", "标准交接文件，研发可在「任务装配台」直接导入。", "导出交接文件", self._export_file),
            ("③ 生成单行交接口令", "压缩后的 CFSPEC1: 口令，方便通过即时通讯软件直接发给研发。", "生成 CFSPEC1 口令", self._export_token),
        ):
            card, card_layout = make_card((14, 12, 14, 12), 6)
            card_layout.addWidget(wrap_label(title_text, bold=True))
            card_layout.addWidget(muted_label(desc))
            card_layout.addStretch(1)
            btn = QPushButton(button_text)
            btn.clicked.connect(handler)
            card_layout.addWidget(btn)
            if title_text.startswith("②"):
                self.lbl_exported_path = muted_label("")
                self.lbl_exported_path.setVisible(False)
                self.lbl_exported_path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                card_layout.addWidget(self.lbl_exported_path)
            actions.addWidget(card, 1)
        layout.addLayout(actions)

        token_card, token_layout = make_card((14, 12, 14, 12), 8)
        self.card_token = token_card
        token_header = QHBoxLayout()
        token_header.addWidget(wrap_label("交接口令（CFSPEC1:<gzip+base64>）", bold=True))
        token_header.addStretch(1)
        btn_copy_token = QPushButton("复制口令")
        btn_copy_token.clicked.connect(self._copy_token)
        token_header.addWidget(btn_copy_token)
        token_layout.addLayout(token_header)
        self.ed_token = QPlainTextEdit()
        self.ed_token.setReadOnly(True)
        self.ed_token.setFixedHeight(74)
        token_layout.addWidget(self.ed_token)
        token_card.setVisible(False)
        layout.addWidget(token_card)
        layout.addStretch(1)

        bottom = QHBoxLayout()
        btn_restart = QPushButton("开始新的转译")
        btn_restart.clicked.connect(self.reset_all)
        btn_go = primary_button("去任务装配台，装配研发执行提示词 →")
        btn_go.clicked.connect(self._go_assembler)
        bottom.addWidget(btn_restart)
        bottom.addStretch(1)
        bottom.addWidget(btn_go)
        layout.addLayout(bottom)
        return page

    # ------------------------------------------------------------------
    # 步骤与提示
    # ------------------------------------------------------------------
    def _set_step(self, step: int) -> None:
        self._step = step
        self.stack.setCurrentIndex(step)
        for i, lbl in enumerate(self._step_labels):
            if i == step:
                style = (
                    f"color: {GOLD_HI}; font-weight: 700; background-color: {SURFACE_ALT};"
                    f" border: 1px solid {GOLD}; border-radius: 6px;"
                )
            elif i < step:
                style = f"color: {GREEN}; font-weight: 600; border: 1px solid {BORDER}; border-radius: 6px;"
            else:
                style = f"color: {TEXT_MUTED}; border: 1px solid {BORDER}; border-radius: 6px;"
            lbl.setStyleSheet(style)

    def _update_scope_label(self, *_args: Any) -> None:
        project = self.module.current_project()
        name = project["name"] if project else "未关联项目（仅挂载全局业务词典）"
        self.lbl_scope.setText(f"当前词典范围：{name}")

    def _set_loading(self, loading: bool, button: QPushButton, busy_text: str, normal_text: str) -> None:
        self._loading = loading
        button.setEnabled(not loading)
        button.setText(busy_text if loading else normal_text)

    # ------------------------------------------------------------------
    # 第一步：诊断
    # ------------------------------------------------------------------
    def _fill_from_clipboard(self) -> None:
        text = (QApplication.clipboard().text() or "").strip()
        if not text:
            self.module.notify("INFO", "剪贴板中没有文本内容")
            return
        self.ed_raw.setPlainText(text)
        self.module.notify("SUCCESS", "已填入剪贴板内容")

    def _start_clarify(self) -> None:
        if self._loading:
            return
        raw = self.ed_raw.toPlainText().strip()
        if len(raw) < 4:
            QMessageBox.warning(self, "提示", "请先输入完整的口语化需求描述")
            return
        self._set_loading(True, self.btn_start, "正在诊断遗漏边界并生成澄清问题…", "开始智能诊断")
        self.module.notify("INFO", "正在诊断遗漏边界并生成澄清问题…")
        closure_raw = raw
        closure_scenario = self._scenario
        project_id = self.module.current_project_id
        run_worker(
            self,
            lambda: self.module.engine.clarify(project_id, closure_scenario, closure_raw),
            self._on_clarified,
            self._on_clarify_error,
        )

    def _on_clarify_error(self, exc: BaseException) -> None:
        self._set_loading(False, self.btn_start, "", "开始智能诊断")
        QMessageBox.warning(self, "诊断失败", error_text(exc))

    def _on_clarified(self, result: Dict[str, Any]) -> None:
        self._set_loading(False, self.btn_start, "", "开始智能诊断")
        self._spec_id = result["specId"]
        self._clarify = result["result"]
        self._build_questions(self._clarify)
        self._set_step(1)

    def _build_questions(self, clarify: Dict[str, Any]) -> None:
        # 识别出的术语与遗漏风险
        clear_layout(self._insight_layout)
        terms = clarify.get("detectedTerms") or []
        risks = clarify.get("missingRisks") or []
        if terms:
            self._insight_layout.addWidget(section_title("识别出的业务术语与口径提示"))
            for term in terms:
                raw_phrase = term.get("rawPhrase", "")
                matched = term.get("matchedTerm", "")
                note = term.get("note", "")
                text = f"• {raw_phrase} → {matched}" + (f"：{note}" if note else "")
                self._insight_layout.addWidget(wrap_label(text))
        if risks:
            self._insight_layout.addWidget(section_title("识别出的核心遗漏风险"))
            for risk in risks:
                self._insight_layout.addWidget(wrap_label(f"• {risk}", color=GOLD))
        self._insight_card.setVisible(bool(terms or risks))

        # 题目卡片
        while self._questions_layout.count():
            item = self._questions_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        self._question_cards = []
        for idx, question in enumerate(clarify.get("questions") or []):
            card = _QuestionCard(idx, question)
            card.changed.connect(self._update_progress)
            self._questions_layout.addWidget(card)
            self._question_cards.append(card)
        self._questions_layout.addStretch(1)
        self._update_progress()

    def _update_progress(self) -> None:
        total = len(self._question_cards)
        done = sum(
            1
            for card in self._question_cards
            if card.is_undecided() or card.picked() or card.note().strip()
        )
        self.lbl_progress.setText(f"请确认以下边界（已处理 {done} / {total}）")

    def _apply_defaults(self) -> None:
        if not self._clarify:
            return
        count = sum(1 for card in self._question_cards if card.apply_default())
        self._update_progress()
        message = f"已为 {count} 道题应用推荐默认项，可继续调整" if count > 0 else "当前题目没有推荐默认项"
        self.module.notify("SUCCESS" if count > 0 else "INFO", message)

    # ------------------------------------------------------------------
    # 第二步：编译
    # ------------------------------------------------------------------
    def _compile_spec(self) -> None:
        if self._loading or not self._clarify or self._spec_id is None:
            return
        prepared: Dict[str, List[str]] = {}
        unanswered = 0
        for card in self._question_cards:
            qid = card.q["id"]
            if card.is_undecided():
                prepared[qid] = ["待定（业务方暂未确定）"]
                continue
            picked = card.picked()
            if not picked and not card.note().strip():
                unanswered += 1
                continue
            prepared[qid] = list(picked) if picked else ["见补充说明"]
        if unanswered > 0:
            QMessageBox.warning(self, "提示", f"还有 {unanswered} 道题未选择，请勾选选项或点击「待定」跳过")
            return
        notes = {card.q["id"]: card.note() for card in self._question_cards}
        self._set_loading(True, self.btn_compile, "正在编译业务确认清单与增量变更规范…", "编译确认清单与规范")
        self.module.notify("INFO", "正在编译业务确认清单与增量变更规范…")
        spec_id = self._spec_id
        run_worker(
            self,
            lambda: self.module.engine.compile_spec(spec_id, prepared, notes),
            self._on_compiled,
            self._on_compile_error,
        )

    def _on_compile_error(self, exc: BaseException) -> None:
        self._set_loading(False, self.btn_compile, "", "编译确认清单与规范")
        QMessageBox.warning(self, "编译失败", error_text(exc))

    def _on_compiled(self, spec: Dict[str, Any]) -> None:
        self._set_loading(False, self.btn_compile, "", "编译确认清单与规范")
        self._spec = spec
        self.lbl_review_title.setText(spec.get("title", ""))
        meta = f"单号：{spec.get('specNo', '')} · 场景：{SCENARIO_LABELS.get(spec.get('scenario', ''), spec.get('scenario', ''))}"
        self.lbl_review_meta.setText(meta)
        self.view_checklist.set_content(spec.get("bizChecklistMd", ""))
        self.view_raw.set_content(spec.get("rawInput", ""))
        self.view_delta.set_content(render_delta_spec_md(spec.get("deltaSpec") or {}))
        self.view_prompt.set_content(spec.get("bizPromptMd", ""))
        self.tabs_review.setCurrentIndex(0)
        self._set_step(2)

    # ------------------------------------------------------------------
    # 第三步：定稿与导出
    # ------------------------------------------------------------------
    def _confirm_spec(self) -> None:
        if self._loading or not self._spec:
            return
        self._set_loading(True, self.btn_confirm, "正在确认定稿并生成正式单号…", "确认定稿并导出交接包")
        spec_id = self._spec["id"]
        run_worker(
            self,
            lambda: self.module.engine.confirm_spec(spec_id),
            self._on_confirmed,
            self._on_confirm_error,
        )

    def _on_confirm_error(self, exc: BaseException) -> None:
        self._set_loading(False, self.btn_confirm, "", "确认定稿并导出交接包")
        QMessageBox.warning(self, "定稿失败", error_text(exc))

    def _on_confirmed(self, spec: Dict[str, Any]) -> None:
        self._set_loading(False, self.btn_confirm, "", "确认定稿并导出交接包")
        self._spec = spec
        self._token = ""
        self.lbl_done_specno.setText(spec.get("specNo", ""))
        self.lbl_done_title.setText(spec.get("title", ""))
        self.card_token.setVisible(False)
        self.ed_token.clear()
        self.lbl_exported_path.setText("")
        self.lbl_exported_path.setVisible(False)
        self._set_step(3)
        self.module.notify("SUCCESS", f"已确认定稿：{spec.get('specNo', '')}")

    def reset_all(self) -> None:
        self._clarify = None
        self._spec_id = None
        self._spec = None
        self._token = ""
        self.ed_raw.clear()
        self.view_checklist.clear()
        self.view_raw.clear()
        self.view_delta.clear()
        self.view_prompt.clear()
        self.card_token.setVisible(False)
        self.ed_token.clear()
        self.lbl_exported_path.setText("")
        self.lbl_exported_path.setVisible(False)
        while self._questions_layout.count():
            item = self._questions_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        self._questions_layout.addStretch(1)
        self._question_cards = []
        self._set_step(0)

    def _copy_biz_prompt(self) -> None:
        if not self._spec:
            return
        text = self._spec.get("bizPromptMd", "")
        if not text:
            return
        copy_to_clipboard(text)
        self.module.notify("SUCCESS", "专业提示词已复制")

    def _export_file(self) -> None:
        if not self._spec:
            return
        try:
            default_name, content = self.module.engine.export_transfer_file(self._spec["id"])
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "导出失败", error_text(exc))
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "导出 .cfspec.json 交接文件", default_name, "ContextForge Spec (*.json)"
        )
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8", newline="") as f:
                f.write(content)
        except OSError as exc:
            QMessageBox.critical(self, "导出失败", error_text(exc))
            return
        self.lbl_exported_path.setText(path)
        self.lbl_exported_path.setVisible(True)
        self.module.notify("SUCCESS", f"已导出交接文件：{path}")

    def _export_token(self) -> None:
        if not self._spec:
            return
        try:
            token = self.module.engine.export_token(self._spec["id"])
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "导出失败", error_text(exc))
            return
        self._token = token
        self.ed_token.setPlainText(token)
        self.card_token.setVisible(True)
        self.module.notify("SUCCESS", "已生成单行交接口令，可直接复制发给研发")

    def _copy_token(self) -> None:
        if not self._token:
            return
        copy_to_clipboard(self._token)
        self.module.notify("SUCCESS", "交接口令已复制")

    def _go_assembler(self) -> None:
        self.module.show_page("task_assembler")
        page = self.module.page("task_assembler")
        if page is not None and self._spec is not None:
            page.select_spec(self._spec["id"])
