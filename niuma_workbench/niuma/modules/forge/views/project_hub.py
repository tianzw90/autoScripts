"""本地仓库总览：绑定 / 扫描 / 健康分 / 规则工坊与体检入口。"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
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

from niuma.modules.forge.views.common import (
    clear_layout,
    danger_button,
    error_text,
    format_iso_time,
    make_card,
    muted_label,
    primary_button,
    tag_label,
    wrap_label,
)
from niuma.modules.forge.views.doctor_dialog import DoctorDialog
from niuma.modules.forge.views.scan_dialog import ProjectScanDialog
from niuma.ui.theme import GOLD, GREEN, RED, TEXT_MUTED


def health_color(score: Optional[int]) -> str:
    if score is None:
        return TEXT_MUTED
    if score >= 85:
        return GREEN
    if score >= 60:
        return GOLD
    return RED


class ProjectHubPage(QWidget):
    """本地仓库总览页面。"""

    def __init__(self, module: Any, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.module = module
        self._build_ui()
        self.module.projects_changed.connect(self._render)
        self.module.current_project_changed.connect(self._render)

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(10)

        header = QHBoxLayout()
        header.setSpacing(8)
        title_box = QVBoxLayout()
        title_box.setSpacing(2)
        title = QLabel("本地仓库总览")
        title.setStyleSheet("font-size: 15pt; font-weight: 700;")
        title_box.addWidget(title)
        title_box.addWidget(
            muted_label("绑定本地代码仓库，纯本地静态扫描技术栈、验证命令与标杆文件，并生成初始原子规则草稿")
        )
        header.addLayout(title_box, 1)
        btn_refresh = QPushButton("刷新")
        btn_refresh.clicked.connect(self.module.refresh_projects)
        btn_bind = primary_button("绑定本地仓库")
        btn_bind.clicked.connect(self._open_create)
        header.addWidget(btn_refresh, 0, Qt.AlignmentFlag.AlignBottom)
        header.addWidget(btn_bind, 0, Qt.AlignmentFlag.AlignBottom)
        outer.addLayout(header)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._host = QWidget()
        self._list_layout = QVBoxLayout(self._host)
        self._list_layout.setContentsMargins(0, 0, 6, 0)
        self._list_layout.setSpacing(10)
        scroll.setWidget(self._host)
        outer.addWidget(scroll, 1)

    def on_show(self) -> None:
        self._render()

    # ------------------------------------------------------------------
    def _render(self, *_args: Any) -> None:
        clear_layout(self._list_layout)
        projects: List[Dict[str, Any]] = list(self.module.projects)
        if not projects:
            card, card_layout = make_card((16, 30, 16, 30), 10)
            lbl = QLabel("尚未绑定任何本地代码仓库")
            lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lbl.setObjectName("muted")
            card_layout.addWidget(lbl)
            btn = primary_button("选择本地目录并开始扫描")
            btn.clicked.connect(self._open_create)
            card_layout.addWidget(btn, 0, Qt.AlignmentFlag.AlignHCenter)
            self._list_layout.addWidget(card)
            self._list_layout.addStretch(1)
            return

        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(10)
        for idx, project in enumerate(projects):
            grid.addWidget(self._make_project_card(project), idx // 2, idx % 2)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        self._list_layout.addLayout(grid)
        self._list_layout.addStretch(1)

    def _make_project_card(self, project: Dict[str, Any]) -> QFrame:
        card, layout = make_card((16, 14, 16, 14), 8)
        is_current = self.module.current_project_id == project["id"]

        top = QHBoxLayout()
        top.setSpacing(8)
        left = QVBoxLayout()
        left.setSpacing(4)
        name_row = QHBoxLayout()
        name_row.setSpacing(6)
        name_label = QLabel(project["name"])
        name_label.setStyleSheet("font-size: 11.5pt; font-weight: 700;")
        name_row.addWidget(name_label)
        if is_current:
            name_row.addWidget(tag_label("当前项目", "success"))
        code_label = tag_label(project["projectCode"], "muted")
        code_label.setStyleSheet(code_label.styleSheet() + " font-family: Consolas;")
        name_row.addWidget(code_label)
        name_row.addStretch(1)
        left.addLayout(name_row)
        path_label = muted_label(project["rootPath"])
        path_label.setStyleSheet(f"color: {TEXT_MUTED}; font-family: Consolas; font-size: 8.5pt;")
        left.addWidget(path_label)
        top.addLayout(left, 1)

        score = project.get("lastAuditScore")
        score_box = QVBoxLayout()
        score_box.setSpacing(0)
        score_label = QLabel("—" if score is None else str(score))
        score_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        score_label.setStyleSheet(f"font-size: 22pt; font-weight: 700; color: {health_color(score)};")
        score_box.addWidget(score_label)
        caption = muted_label("规则健康分", wrap=False)
        caption.setAlignment(Qt.AlignmentFlag.AlignCenter)
        score_box.addWidget(caption)
        top.addLayout(score_box)
        layout.addLayout(top)

        # 技术栈标签
        stack = project.get("techStack") or {}
        tech_tags = [
            *(stack.get("languages") or []),
            *(stack.get("frameworks") or []),
            *(stack.get("databases") or []),
            *(stack.get("buildTools") or []),
        ]
        tags_row = QHBoxLayout()
        tags_row.setSpacing(5)
        if tech_tags:
            for tag in tech_tags:
                tags_row.addWidget(tag_label(tag, "info"))
            tags_row.addStretch(1)
            layout.addLayout(tags_row)
        else:
            layout.addWidget(muted_label("未识别到技术栈"))

        # 验证命令
        verify_cmds = project.get("verifyCmds") or []
        layout.addWidget(muted_label(f"验证命令（{len(verify_cmds)}）"))
        if verify_cmds:
            for cmd in verify_cmds[:4]:
                cmd_label = QLabel(f"{cmd.get('label', '')}：{cmd.get('command', '')}")
                cmd_label.setWordWrap(True)
                cmd_label.setStyleSheet("font-family: Consolas; font-size: 8.5pt;")
                layout.addWidget(cmd_label)
        else:
            layout.addWidget(muted_label("（未登记）"))

        meta_parts = [
            f"标杆文件：{len(project.get('goldenFiles') or [])} 个",
            f"行数预算：{project.get('rootLineBudget', 120)} 行",
            f"仅本地生效：{'默认开启' if project.get('localOnlyDefault') else '默认关闭'}",
        ]
        if project.get("lastScannedAt"):
            meta_parts.append(f"扫描于：{format_iso_time(project['lastScannedAt'])}")
        layout.addWidget(muted_label("    ".join(meta_parts)))

        divider = QFrame()
        divider.setObjectName("divider")
        divider.setFrameShape(QFrame.Shape.HLine)
        layout.addWidget(divider)

        buttons = QHBoxLayout()
        buttons.setSpacing(6)
        if not is_current:
            btn_use = primary_button("设为当前")
            btn_use.clicked.connect(lambda _=False, p=project: self._use_project(p))
            buttons.addWidget(btn_use)
        btn_rules = QPushButton("规则工坊")
        btn_rules.clicked.connect(lambda _=False, p=project: self._go_rule_studio(p))
        btn_doctor = QPushButton("规则体检")
        btn_doctor.clicked.connect(lambda _=False, p=project: self._open_doctor(p))
        btn_rescan = QPushButton("重新扫描")
        btn_rescan.clicked.connect(lambda _=False, p=project: self._open_rescan(p))
        btn_delete = danger_button("删除")
        btn_delete.clicked.connect(lambda _=False, p=project: self._remove_project(p))
        for btn in (btn_rules, btn_doctor, btn_rescan):
            buttons.addWidget(btn)
        buttons.addStretch(1)
        buttons.addWidget(btn_delete)
        layout.addLayout(buttons)
        return card

    # ------------------------------------------------------------------
    def _use_project(self, project: Dict[str, Any]) -> None:
        self.module.set_current_project(project["id"])
        self.module.notify("SUCCESS", f"已切换当前项目：{project['name']}")

    def _go_rule_studio(self, project: Dict[str, Any]) -> None:
        self.module.set_current_project(project["id"])
        self.module.show_page("rule_studio")

    def _open_doctor(self, project: Dict[str, Any]) -> None:
        DoctorDialog(self, self.module, project["id"]).exec()

    def _open_create(self) -> None:
        dialog = ProjectScanDialog(self, self.module, None)
        if dialog.exec() == ProjectScanDialog.DialogCode.Accepted and dialog.result_project:
            project = dialog.result_project
            self.module.refresh_projects()
            self.module.set_current_project(project["id"])

    def _open_rescan(self, project: Dict[str, Any]) -> None:
        dialog = ProjectScanDialog(self, self.module, project)
        if dialog.exec() == ProjectScanDialog.DialogCode.Accepted and dialog.result_project:
            saved = dialog.result_project
            self.module.refresh_projects()
            self.module.set_current_project(saved["id"])

    def _remove_project(self, project: Dict[str, Any]) -> None:
        answer = QMessageBox.question(
            self,
            "删除确认",
            f"确定删除项目「{project['name']}」吗？该项目下的规则卡片与体检记录将一并删除。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            self.module.store.delete_project(project["id"])
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "删除失败", error_text(exc))
            return
        if self.module.current_project_id == project["id"]:
            self.module.set_current_project(None)
        self.module.notify("SUCCESS", "已删除项目")
        self.module.refresh_projects()
