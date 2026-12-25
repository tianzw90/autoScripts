"""合同下发模块：14 个业务页 + 基础设置、JSON 预览与合同/框架下发。"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QButtonGroup,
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
    QStackedWidget,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from niuma.modules.contract.config import (
    ContractConfigStore,
    load_default_config,
)
from niuma.modules.contract.constants import (
    CHOICES,
    CONTRACT_MAIN_EXT_GROUPS,
    CONTRACT_MAIN_GROUPS,
    FRAME_MAIN_GROUPS,
    PAY_TYPE_LABELS,
    PROGRESS_CHOICES,
    SEAL_MAIN_GROUPS,
)
from niuma.modules.contract.services.api import (
    fetch_token,
    is_success,
    post_json,
    result_detail,
)
from niuma.modules.contract.services.data import (
    DailySerial,
    gen_id19,
    prepare_contract_payload,
    prepare_frame_payload,
    validate_data,
)
from niuma.modules.contract.views.list_editor import ListEditor
from niuma.modules.contract.views.object_form import ObjectForm
from niuma.ui.theme import (
    BORDER,
    GOLD,
    GREEN,
    RED,
    SURFACE_ALT,
    TEXT_MUTED,
    mark_kind,
)
from niuma.ui.worker_threads import WorkerThread


LogFn = Callable[[str, str], None]

NAV_GROUPS: List[Tuple[str, List[Tuple[str, str]]]] = [
    ("合同数据", [
        ("contract_main", "合同主表"),
        ("contract_ext", "合同扩展"),
    ]),
    ("业务明细", [
        ("signs", "签署方（乙方）"),
        ("guarantees", "保函 / 担保"),
        ("targets", "标的物 / 物料"),
        ("progress", "履约进度 / 付款"),
        ("companies", "适用公司"),
        ("performers", "承办 / 履约人员"),
        ("seal", "用印 / 盖章"),
        ("files", "附件"),
    ]),
    ("框架协议（仅 frame）", [
        ("frame_main", "框架主体"),
        ("frame_signs", "签约主体"),
        ("frame_companys", "适用单位"),
        ("frame_targets", "标的物"),
    ]),
]

LIST_OVERRIDES = {"id": "主键ID（自动生成）", "contractId": "合同ID（自动填充）"}
FRAME_LIST_OVERRIDES = dict(LIST_OVERRIDES)
FRAME_LIST_OVERRIDES["frameContId"] = "框架协议ID（自动填充）"


class ContractModule(QWidget):
    """合同 / 框架协议下发引擎。"""

    def __init__(
        self,
        log_fn: LogFn,
        parent: Optional[QWidget] = None,
        config_store: Optional[ContractConfigStore] = None,
    ) -> None:
        super().__init__(parent)
        self.log_fn = log_fn
        self._store = config_store or ContractConfigStore()
        self._default_config = load_default_config()

        self._config_data, self._config_source, self._config_kind = (
            self._store.load_startup()
        )
        self._store.ensure_state_import()

        self._token: Optional[str] = None
        self._token_key: Optional[Tuple[str, str, str]] = None
        self._running = False
        self._closing = False
        self._initialized = False
        self._first_shown = False
        self._current_page = "contract_main"
        self._workers: List[WorkerThread] = []
        self._nav_buttons: Dict[str, QPushButton] = {}
        self._pages: Dict[str, QWidget] = {}

        self._build_ui()
        self._apply_config(self._config_data)
        self._show_page("contract_main")

    # ------------------------------------------------------------------
    # 界面
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        outer.addWidget(self._build_nav())

        main = QWidget()
        main_layout = QVBoxLayout(main)
        main_layout.setContentsMargins(12, 0, 0, 0)
        main_layout.setSpacing(10)
        main_layout.addWidget(self._build_control())
        self.page_stack = QStackedWidget()
        main_layout.addWidget(self.page_stack, 1)
        self.lbl_status = QLabel("就绪")
        self.lbl_status.setObjectName("muted")
        main_layout.addWidget(self.lbl_status)
        outer.addWidget(main, 1)

        self._build_pages()

    def _build_nav(self) -> QWidget:
        nav = QWidget()
        nav.setObjectName("sidebar")
        nav.setFixedWidth(220)
        layout = QVBoxLayout(nav)
        layout.setContentsMargins(10, 14, 10, 12)
        layout.setSpacing(4)

        title = QLabel("合同 / 框架协议")
        title.setStyleSheet("font-weight: 700; font-size: 13pt;")
        layout.addWidget(title)
        subtitle = QLabel("填写业务数据 · 预览 · 下发")
        subtitle.setObjectName("brandSubtitle")
        subtitle.setWordWrap(True)
        layout.addWidget(subtitle)
        layout.addSpacing(6)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        container = QWidget()
        container_layout = QVBoxLayout(container)
        container_layout.setContentsMargins(0, 0, 0, 0)
        container_layout.setSpacing(2)

        self._nav_group = QButtonGroup(self)
        self._nav_group.setExclusive(True)
        self._frame_nav_buttons: List[QPushButton] = []
        self._frame_group_label: Optional[QLabel] = None

        for group_title, items in NAV_GROUPS:
            group_label = QLabel(group_title)
            group_label.setObjectName("brandSubtitle")
            group_label.setStyleSheet("font-weight: 700; padding-top: 8px;")
            container_layout.addWidget(group_label)
            if group_title.startswith("框架协议"):
                self._frame_group_label = group_label
            for key, label in items:
                button = QPushButton(label)
                button.setObjectName("navButton")
                button.setCheckable(True)
                button.setCursor(Qt.CursorShape.PointingHandCursor)
                button.setMinimumHeight(32)
                button.clicked.connect(
                    lambda _checked=False, page_key=key: self._show_page(page_key)
                )
                self._nav_group.addButton(button)
                container_layout.addWidget(button)
                self._nav_buttons[key] = button
                if key.startswith("frame_"):
                    self._frame_nav_buttons.append(button)
        container_layout.addStretch(1)
        scroll.setWidget(container)
        layout.addWidget(scroll, 1)

        line = QFrame()
        line.setFixedHeight(1)
        line.setStyleSheet(f"background: {BORDER};")
        layout.addWidget(line)

        self.btn_settings = QPushButton("基础设置")
        self.btn_settings.setObjectName("navButton")
        self.btn_settings.setCheckable(True)
        self.btn_settings.clicked.connect(
            lambda: self._show_page("settings")
        )
        self._nav_group.addButton(self.btn_settings)
        self._nav_buttons["settings"] = self.btn_settings
        layout.addWidget(self.btn_settings)
        return nav

    def _group_box(self, label: str, widget: QWidget) -> QWidget:
        box = QWidget()
        layout = QVBoxLayout(box)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(3)
        caption = QLabel(label)
        caption.setObjectName("muted")
        layout.addWidget(caption)
        layout.addWidget(widget)
        return box

    def _build_control(self) -> QWidget:
        card = QFrame()
        card.setObjectName("card")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(10)

        controls = QHBoxLayout()
        controls.setSpacing(14)

        self.cmb_mode = QComboBox()
        self.cmb_mode.addItems(["合同(contract)", "订单(order)", "框架(frame)"])
        self.cmb_net = QComboBox()
        self.cmb_net.addItems(["外网(01)", "内网(02)", "两个都发"])
        self.cmb_push = QComboBox()
        self.cmb_push.addItems(["新增(add)", "更新(update)"])

        controls.addWidget(self._group_box("下发模式", self.cmb_mode))
        controls.addWidget(self._group_box("密级", self.cmb_net))
        controls.addWidget(self._group_box("推送类型", self.cmb_push))

        id_box = QWidget()
        id_layout = QHBoxLayout(id_box)
        id_layout.setContentsMargins(0, 0, 0, 0)
        id_layout.setSpacing(6)
        self.ed_contract_id = QLineEdit()
        self.ed_contract_id.setMinimumWidth(190)
        self.btn_new_id = QPushButton("生成")
        id_layout.addWidget(self.ed_contract_id)
        id_layout.addWidget(self.btn_new_id)
        controls.addWidget(self._group_box("合同 ID", id_box))

        controls.addStretch(1)
        self.token_badge = QLabel("Token：未获取")
        self.token_badge.setObjectName("muted")
        self._set_token_status("Token：未获取", "none")
        controls.addWidget(self.token_badge)
        layout.addLayout(controls)

        actions = QHBoxLayout()
        actions.setSpacing(6)
        self.btn_token = QPushButton("获取 Token")
        self.btn_preview = QPushButton("预览 JSON")
        self.btn_push = QPushButton("下发")
        self.btn_push.setMinimumWidth(110)
        self.btn_push.setMinimumHeight(34)
        mark_kind(self.btn_push, "primary")
        self.btn_save_config = QPushButton("保存配置")
        self.btn_load_config = QPushButton("加载配置")
        self.btn_reset = QPushButton("恢复默认")
        mark_kind(self.btn_reset, "ghost")
        for button in (
            self.btn_token,
            self.btn_preview,
            self.btn_push,
            self.btn_save_config,
            self.btn_load_config,
            self.btn_reset,
        ):
            actions.addWidget(button)
        actions.addStretch(1)
        layout.addLayout(actions)

        self.cmb_mode.currentIndexChanged.connect(self._on_mode_change)
        self.cmb_net.currentIndexChanged.connect(self._on_net_change)
        self.btn_new_id.clicked.connect(self._new_contract_id)
        self.btn_token.clicked.connect(self._get_token)
        self.btn_preview.clicked.connect(self._preview)
        self.btn_push.clicked.connect(self._push)
        self.btn_save_config.clicked.connect(self._save_config)
        self.btn_load_config.clicked.connect(self._load_config)
        self.btn_reset.clicked.connect(self._reset_defaults)
        return card

    # ------------------------------------------------------------------
    # 页面
    # ------------------------------------------------------------------
    def _new_page(self, key: str, title: str, desc: str) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(4, 8, 4, 8)
        layout.setSpacing(6)

        title_label = QLabel(title)
        title_label.setStyleSheet("font-size: 17pt; font-weight: 700;")
        layout.addWidget(title_label)
        line = QFrame()
        line.setFixedHeight(2)
        line.setFixedWidth(36)
        line.setStyleSheet(f"background: {GOLD};")
        layout.addWidget(line)
        desc_label = QLabel(desc)
        desc_label.setObjectName("muted")
        desc_label.setWordWrap(True)
        layout.addWidget(desc_label)

        body = QWidget()
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(0, 6, 0, 0)
        body_layout.setSpacing(0)
        layout.addWidget(body, 1)

        self.page_stack.addWidget(page)
        self._pages[key] = page
        return body

    def _build_pages(self) -> None:
        data = self._default_config

        body = self._new_page(
            "contract_main", "合同主表",
            "合同主体、金额、组织、人员、状态等核心字段",
        )
        self.form_main = ObjectForm(
            data.get("contractMain") or {},
            choices=CHOICES,
            label_overrides={
                "id": "合同ID（上方自动生成）",
                "oldContractId": "原合同ID（自动填充）",
                "frameContractId": "框架合同ID（自动填充）",
                "classification": "密级（由上方密级选择决定）",
                "signType": "签约类型（由上方模式决定）",
            },
            groups=CONTRACT_MAIN_GROUPS,
        )
        body.layout().addWidget(self.form_main)
        self.form_main.set_state("classification", False)
        self.form_main.set_state("signType", False)
        for key in ("id", "oldContractId", "frameContractId"):
            self.form_main.set_state(key, False)

        body = self._new_page(
            "contract_ext", "合同扩展",
            "签约主体、我方信息、合同条款、保函、金融、装运等扩展字段",
        )
        self.form_ext = ObjectForm(
            data.get("contractMainExt") or {},
            choices=CHOICES,
            label_overrides={
                "id": "扩展表主键ID",
                "contractId": "合同ID（自动填充）",
            },
            groups=CONTRACT_MAIN_EXT_GROUPS,
        )
        body.layout().addWidget(self.form_ext)

        self.ed_signs = self._list_page(
            "signs", "签署方（乙方）",
            "合同相对方 / 供应商信息，可维护多行",
            data.get("contractSignList") or [],
            [
                ("partner", "供应商名称", 180),
                ("accountName", "开户名", 180),
                ("apportionedAmount", "分摊金额", 120),
                ("bankAccount", "银行账号", 180),
            ],
            LIST_OVERRIDES,
        )
        self.ed_guarantees = self._list_page(
            "guarantees", "保函 / 担保",
            "保函类型、金额、性质、有效期等",
            data.get("contractGuaranteeList") or [],
            [
                ("partner", "供应商名称", 180),
                ("guaranteeType", "保函类型", 120),
                ("guaranteeAmount", "保函金额", 120),
                ("guaranteeNature", "保函性质", 120),
            ],
            LIST_OVERRIDES,
        )
        self.ed_targets = self._list_page(
            "targets", "标的物 / 物料",
            "合同标的明细，可维护多行",
            data.get("contractTargetList") or [],
            [
                ("materialCode", "物料编码", 120),
                ("materialName", "物料名称", 180),
                ("num", "数量", 80),
                ("priceYes", "含税单价", 110),
                ("totalAmountYes", "含税总额", 110),
            ],
            LIST_OVERRIDES,
        )
        self.ed_progress = self._list_page(
            "progress", "履约进度 / 付款",
            "履约节点、计划金额、付款类型；终验节点可点“新增终验节点”快速添加",
            data.get("contractProgressList") or [],
            [
                ("nodeName", "节点名称", 140),
                ("completionDate", "计划完成日期", 130),
                ("paymentTime", "付款时间", 150),
                ("planAmount", "计划金额", 110),
                ("payType", "付款类型", 140),
            ],
            {**LIST_OVERRIDES, "payType": "付款 / 验收类型"},
            choices=PROGRESS_CHOICES,
            display_maps={"payType": PAY_TYPE_LABELS},
        )
        self.ed_progress.add_button(
            "新增终验节点", self._add_final_acceptance_node
        )
        self.ed_companies = self._list_page(
            "companies", "适用公司", "合同适用单位",
            data.get("applicableCompanyList") or [],
            [
                ("applicableCompany", "适用单位名称", 220),
                ("applicableCompanyCode", "适用单位编码", 220),
                ("applicableCompanyId", "适用单位ID", 140),
            ],
            LIST_OVERRIDES,
        )
        self.ed_performers = self._list_page(
            "performers", "承办 / 履约人员",
            "履约人工号、部门、主数据 ID",
            data.get("contractPerformerList") or [],
            [
                ("undertaker", "履约人姓名", 160),
                ("undertakeCode", "履约人工号", 120),
                ("undertakeDept", "履约部门", 220),
            ],
            LIST_OVERRIDES,
        )

        # 用印 / 盖章
        seal_data = data.get("sealDetailVO") or {}
        seal_main = {
            key: value for key, value in seal_data.items()
            if key not in ("sealItems", "sealSignList")
        }
        body = self._new_page(
            "seal", "用印 / 盖章", "用印基本信息、用印明细、签章明细"
        )
        card = QFrame()
        card.setObjectName("card")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(12, 12, 12, 12)
        tabs = QTabWidget()
        tab_main = QWidget()
        tab_main_layout = QVBoxLayout(tab_main)
        tab_main_layout.setContentsMargins(0, 0, 0, 0)
        self.form_seal = ObjectForm(
            seal_main,
            choices=CHOICES,
            label_overrides={
                "id": "用印信息主键ID",
                "contractId": "合同ID（自动填充）",
            },
            groups=SEAL_MAIN_GROUPS,
        )
        tab_main_layout.addWidget(self.form_seal)
        tabs.addTab(tab_main, "用印基本信息")

        tab_items = QWidget()
        tab_items_layout = QVBoxLayout(tab_items)
        tab_items_layout.setContentsMargins(0, 0, 0, 0)
        self.ed_seal_items = ListEditor(
            seal_data.get("sealItems") or [],
            [
                ("undertaker", "承办人", 140),
                ("undertakeDept", "承办部门", 220),
                ("undertakeDeptId", "承办部门ID", 140),
            ],
            choices=CHOICES,
            label_overrides={"id": "主键ID（自动生成）"},
        )
        tab_items_layout.addWidget(self.ed_seal_items)
        tabs.addTab(tab_items, "用印明细")

        tab_signs = QWidget()
        tab_signs_layout = QVBoxLayout(tab_signs)
        tab_signs_layout.setContentsMargins(0, 0, 0, 0)
        self.ed_seal_signs = ListEditor(
            seal_data.get("sealSignList") or [],
            [
                ("partner", "供应商名称", 180),
                ("signatory", "签字人", 120),
                ("isAuthorization", "是否授权", 100),
            ],
            choices=CHOICES,
            label_overrides={"id": "主键ID（自动生成）"},
        )
        tab_signs_layout.addWidget(self.ed_seal_signs)
        tabs.addTab(tab_signs, "签章明细")
        card_layout.addWidget(tabs)
        body.layout().addWidget(card)

        self.ed_files = self._list_page(
            "files", "附件", "合同附件列表",
            data.get("fileList") or [],
            [
                ("fileName", "文件名", 260),
                ("fileType", "文件类型", 140),
                ("fileTypeName", "文件类型名称", 140),
            ],
            {},
        )

        # 框架协议
        body = self._new_page(
            "frame_main", "框架协议主体",
            "仅在模式=框架(frame)时，合同下发成功后会继续下发",
        )
        self.form_frame = ObjectForm(
            data.get("frameContMain") or {},
            choices=CHOICES,
            label_overrides={
                "id": "框架协议主键ID",
                "contractId": "合同ID（自动填充）",
            },
            groups=FRAME_MAIN_GROUPS,
        )
        body.layout().addWidget(self.form_frame)

        self.ed_frame_signs = self._list_page(
            "frame_signs", "框架签约主体",
            "框架协议的乙方 / 供应商",
            data.get("signs") or [],
            [
                ("partner", "供应商名称", 180),
                ("accountName", "开户名", 180),
                ("apportionedAmount", "分摊金额", 120),
                ("bankAccount", "银行账号", 180),
            ],
            FRAME_LIST_OVERRIDES,
        )
        self.ed_frame_companys = self._list_page(
            "frame_companys", "框架适用单位",
            "框架协议的适用单位",
            data.get("companys") or [],
            [
                ("applicableCompany", "适用单位名称", 220),
                ("applicableCompanyCode", "适用单位编码", 220),
                ("applicableCompanyId", "适用单位ID", 140),
            ],
            FRAME_LIST_OVERRIDES,
        )
        self.ed_frame_targets = self._list_page(
            "frame_targets", "框架标的物",
            "框架协议的标的物明细",
            data.get("targets") or [],
            [
                ("materialCode", "物料编码", 120),
                ("materialName", "物料名称", 180),
                ("priceYes", "含税单价", 110),
                ("taxRate", "税率", 80),
                ("unit", "单位", 70),
            ],
            FRAME_LIST_OVERRIDES,
        )

        self._build_settings_page()

    def _list_page(
        self,
        key: str,
        title: str,
        desc: str,
        rows: List[Dict[str, Any]],
        columns: List[Tuple[str, str, int]],
        overrides: Dict[str, str],
        choices: Optional[Dict[str, Any]] = None,
        display_maps: Optional[Dict[str, Dict[str, Any]]] = None,
    ) -> ListEditor:
        body = self._new_page(key, title, desc)
        card = QFrame()
        card.setObjectName("card")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(12, 12, 12, 12)
        editor = ListEditor(
            rows,
            columns,
            choices=choices or CHOICES,
            label_overrides=overrides,
            display_maps=display_maps,
        )
        card_layout.addWidget(editor)
        body.layout().addWidget(card)
        return editor

    def _build_settings_page(self) -> None:
        body = self._new_page(
            "settings", "基础设置", "接口地址、密钥、超时与自动编号"
        )
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        container = QWidget()
        container_layout = QVBoxLayout(container)
        container_layout.setContentsMargins(0, 0, 0, 0)
        card = QFrame()
        card.setObjectName("card")
        card_layout = QGridLayout(card)
        card_layout.setContentsMargins(24, 20, 24, 20)
        card_layout.setHorizontalSpacing(12)
        card_layout.setVerticalSpacing(8)

        title = QLabel("接口配置")
        title.setStyleSheet("font-weight: 700; font-size: 11pt;")
        card_layout.addWidget(title, 0, 0, 1, 2)

        self.ed_base_url = QLineEdit()
        self.ed_public_key = QLineEdit()
        self.ed_private_key = QLineEdit()
        self.ed_private_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.ed_timeout = QLineEdit()
        fields = [
            ("接口地址", self.ed_base_url),
            ("公钥", self.ed_public_key),
            ("私钥", self.ed_private_key),
            ("超时时间（秒）", self.ed_timeout),
        ]
        row = 1
        for label_text, widget in fields:
            label = QLabel(label_text)
            label.setObjectName("muted")
            label.setAlignment(
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
            )
            card_layout.addWidget(label, row, 0)
            card_layout.addWidget(widget, row, 1)
            row += 1
        card_layout.setColumnStretch(1, 1)

        self.chk_show_private = QCheckBox("显示私钥")
        self.chk_show_private.toggled.connect(self._toggle_private_key)
        card_layout.addWidget(self.chk_show_private, row, 1)
        row += 1

        line = QFrame()
        line.setFixedHeight(1)
        line.setStyleSheet(f"background: {BORDER};")
        card_layout.addWidget(line, row, 0, 1, 2)
        row += 1

        options = QLabel("下发选项")
        options.setStyleSheet("font-weight: 700; font-size: 11pt;")
        card_layout.addWidget(options, row, 0, 1, 2)
        row += 1

        self.chk_auto_name = QCheckBox(
            "新增时自动在合同名称后追加日期+流水号（如 _202612080001）"
        )
        self.chk_auto_code = QCheckBox(
            "新增时自动生成合同编号 / 初始编号（推荐）"
        )
        card_layout.addWidget(self.chk_auto_name, row, 1)
        row += 1
        card_layout.addWidget(self.chk_auto_code, row, 1)
        row += 1

        line = QFrame()
        line.setFixedHeight(1)
        line.setStyleSheet(f"background: {BORDER};")
        card_layout.addWidget(line, row, 0, 1, 2)
        row += 1

        hint_title = QLabel("使用说明")
        hint_title.setStyleSheet("font-weight: 700; font-size: 11pt;")
        card_layout.addWidget(hint_title, row, 0, 1, 2)
        row += 1
        hint = QLabel(
            "1. 左侧按业务切换页面：合同主表、合同扩展、签署方、保函、\n"
            "   标的物、履约进度、适用公司、承办/履约人员、用印/盖章、附件、框架协议。\n"
            "2. 模式为“合同(contract)”或“订单(order)”时，只调用合同下发接口。\n"
            "3. 模式为“框架(frame)”时，合同下发成功后，再调用框架协议下发接口。\n"
            "4. 列表页支持新增、编辑、复制、删除、上移、下移；主键 ID 与合同 ID 会自动补齐。\n"
            "5. 新增模式下，合同名称自动追加“_年月日 + 4 位当日流水号”，如 _202612080001。\n"
            "6. 框架协议下的数字组织 ID / 部门 ID 按实际环境填写。"
        )
        hint.setWordWrap(True)
        hint.setObjectName("muted")
        hint.setStyleSheet(
            f"background: {SURFACE_ALT}; border: 1px solid {BORDER}; "
            "border-radius: 8px; padding: 12px;"
        )
        card_layout.addWidget(hint, row, 0, 1, 2)

        container_layout.addWidget(card)
        container_layout.addStretch(1)
        scroll.setWidget(container)
        body.layout().addWidget(scroll)

    # ------------------------------------------------------------------
    # 配置
    # ------------------------------------------------------------------
    def _settings(self) -> Dict[str, Any]:
        try:
            timeout = float(self.ed_timeout.text().strip() or "10")
        except ValueError:
            timeout = 10.0
        return {
            "base_url": self.ed_base_url.text().strip().rstrip("/"),
            "public_key": self.ed_public_key.text().strip(),
            "private_key": self.ed_private_key.text().strip(),
            "timeout": timeout,
            "mode": self._mode_value(),
            "net": self._net_value(),
            "push_type": self._push_type_value(),
            "auto_name": bool(self.chk_auto_name.isChecked()),
            "auto_code": bool(self.chk_auto_code.isChecked()),
        }

    def _make_token_key(self, settings: Dict[str, Any]) -> Tuple[str, str, str]:
        return (
            settings["base_url"],
            settings["public_key"],
            settings["private_key"],
        )

    def _mode_value(self) -> str:
        text = self.cmb_mode.currentText()
        if "frame" in text:
            return "frame"
        if "order" in text:
            return "order"
        return "contract"

    def _net_value(self) -> str:
        text = self.cmb_net.currentText()
        if "01" in text or "外网" in text:
            return "01"
        if "02" in text or "内网" in text:
            return "02"
        return "both"

    def _push_type_value(self) -> str:
        return "update" if "update" in self.cmb_push.currentText() else "add"

    def _get_form_data(self) -> Dict[str, Any]:
        seal_main = self.form_seal.get_data()
        seal_main["sealItems"] = self.ed_seal_items.get_rows()
        seal_main["sealSignList"] = self.ed_seal_signs.get_rows()
        return {
            "contractSignList": self.ed_signs.get_rows(),
            "contractGuaranteeList": self.ed_guarantees.get_rows(),
            "contractTargetList": self.ed_targets.get_rows(),
            "contractProgressList": self.ed_progress.get_rows(),
            "contractMain": self.form_main.get_data(),
            "applicableCompanyList": self.ed_companies.get_rows(),
            "contractMainExt": self.form_ext.get_data(),
            "contractPerformerList": self.ed_performers.get_rows(),
            "sealDetailVO": seal_main,
            "fileList": self.ed_files.get_rows(),
            "frameContMain": self.form_frame.get_data(),
            "signs": self.ed_frame_signs.get_rows(),
            "companys": self.ed_frame_companys.get_rows(),
            "targets": self.ed_frame_targets.get_rows(),
        }

    def _set_form_data(self, data: Dict[str, Any]) -> None:
        if "contractMain" in data:
            self.form_main.set_data(data["contractMain"])
        if "contractMainExt" in data:
            self.form_ext.set_data(data["contractMainExt"])
        if "contractSignList" in data:
            self.ed_signs.set_rows(data["contractSignList"])
        if "contractGuaranteeList" in data:
            self.ed_guarantees.set_rows(data["contractGuaranteeList"])
        if "contractTargetList" in data:
            self.ed_targets.set_rows(data["contractTargetList"])
        if "contractProgressList" in data:
            self.ed_progress.set_rows(data["contractProgressList"])
        if "applicableCompanyList" in data:
            self.ed_companies.set_rows(data["applicableCompanyList"])
        if "contractPerformerList" in data:
            self.ed_performers.set_rows(data["contractPerformerList"])
        if "sealDetailVO" in data:
            seal = data["sealDetailVO"]
            self.form_seal.set_data(
                {
                    key: value for key, value in seal.items()
                    if key not in ("sealItems", "sealSignList")
                }
            )
            if "sealItems" in seal:
                self.ed_seal_items.set_rows(seal["sealItems"])
            if "sealSignList" in seal:
                self.ed_seal_signs.set_rows(seal["sealSignList"])
        if "fileList" in data:
            self.ed_files.set_rows(data["fileList"])
        if "frameContMain" in data:
            self.form_frame.set_data(data["frameContMain"])
        if "signs" in data:
            self.ed_frame_signs.set_rows(data["signs"])
        if "companys" in data:
            self.ed_frame_companys.set_rows(data["companys"])
        if "targets" in data:
            self.ed_frame_targets.set_rows(data["targets"])

    def _collect_config(self) -> Dict[str, Any]:
        data = self._get_form_data()
        return {
            "settings": {
                "mode": self.cmb_mode.currentText(),
                "net": self.cmb_net.currentText(),
                "push_type": self.cmb_push.currentText(),
                "contract_id": self.ed_contract_id.text(),
                "base_url": self.ed_base_url.text(),
                "public_key": self.ed_public_key.text(),
                "private_key": self.ed_private_key.text(),
                "timeout": self.ed_timeout.text(),
                "auto_name": bool(self.chk_auto_name.isChecked()),
                "auto_code": bool(self.chk_auto_code.isChecked()),
            },
            **data,
        }

    def _apply_config(self, config: Dict[str, Any]) -> None:
        settings = config.get("settings") or {}
        combo_map = {
            "mode": self.cmb_mode,
            "net": self.cmb_net,
            "push_type": self.cmb_push,
        }
        for key, combo in combo_map.items():
            value = str(settings.get(key) or "")
            index = combo.findText(value)
            if index >= 0:
                combo.setCurrentIndex(index)
        line_map = {
            "contract_id": self.ed_contract_id,
            "base_url": self.ed_base_url,
            "public_key": self.ed_public_key,
            "private_key": self.ed_private_key,
            "timeout": self.ed_timeout,
        }
        for key, widget in line_map.items():
            if key in settings and settings[key] is not None:
                widget.setText(str(settings[key]))
        if "auto_name" in settings:
            self.chk_auto_name.setChecked(bool(settings["auto_name"]))
        elif "auto_net" in settings:
            self.chk_auto_name.setChecked(bool(settings["auto_net"]))
        if "auto_code" in settings:
            self.chk_auto_code.setChecked(bool(settings["auto_code"]))
        self._set_form_data(config)
        self._on_mode_change()
        self._on_net_change()
        if not self.ed_contract_id.text().strip():
            self.ed_contract_id.setText(str(gen_id19()))

    # ------------------------------------------------------------------
    # 导航 / 模式联动
    # ------------------------------------------------------------------
    def _show_page(self, key: str) -> None:
        if key.startswith("frame_") and self._mode_value() != "frame":
            return
        page = self._pages.get(key)
        if page is None:
            return
        self.page_stack.setCurrentWidget(page)
        button = self._nav_buttons.get(key)
        if button is not None:
            button.setChecked(True)
        self._current_page = key

    def _on_mode_change(self) -> None:
        if not hasattr(self, "form_main"):
            return
        mode = self._mode_value()
        self.form_main.set_value("signType", mode)
        self._set_frame_nav_enabled(mode == "frame")
        if mode != "frame" and self._current_page.startswith("frame_"):
            self._show_page("contract_main")

    def _on_net_change(self) -> None:
        if not hasattr(self, "form_main"):
            return
        net = self._net_value()
        self.form_main.set_value("classification", net if net in ("01", "02") else "02")

    def _set_frame_nav_enabled(self, enabled: bool) -> None:
        for button in self._frame_nav_buttons:
            button.setEnabled(enabled)
        if self._frame_group_label is not None:
            self._frame_group_label.setStyleSheet(
                "font-weight: 700; padding-top: 8px;"
                + ("" if enabled else f" color: {TEXT_MUTED};")
            )

    def _sync_id_fields(self) -> None:
        try:
            cid = int(str(self.ed_contract_id.text()).strip())
        except ValueError:
            return
        for key in ("id", "oldContractId", "frameContractId"):
            self.form_main.set_value(key, cid)

    def _new_contract_id(self) -> None:
        cid = gen_id19()
        self.ed_contract_id.setText(str(cid))
        self._sync_id_fields()
        self._log("INFO", f"已生成新的合同ID：{cid}")

    # ------------------------------------------------------------------
    # 日志 / 状态 / Token
    # ------------------------------------------------------------------
    def _log(self, level: str, message: str) -> None:
        try:
            self.log_fn(level, message)
        except Exception:
            pass

    def _set_status(self, text: str) -> None:
        self.lbl_status.setText(text)

    def _toggle_private_key(self, checked: bool) -> None:
        self.ed_private_key.setEchoMode(
            QLineEdit.EchoMode.Normal
            if checked
            else QLineEdit.EchoMode.Password
        )

    def _set_token_status(self, text: str, state: str) -> None:
        colors = {
            "busy": GOLD,
            "ok": GREEN,
            "err": RED,
            "none": TEXT_MUTED,
        }
        color = colors.get(state, TEXT_MUTED)
        self.token_badge.setText(text)
        self.token_badge.setStyleSheet(
            f"color: {color}; border: 1px solid {BORDER}; "
            "border-radius: 6px; padding: 5px 10px; font-weight: 600;"
        )

    def _get_token(self) -> None:
        settings = self._settings()
        if not settings["base_url"]:
            QMessageBox.critical(self, "错误", "请先填写接口地址")
            return
        self.btn_token.setEnabled(False)
        self._set_token_status("Token：获取中...", "busy")
        worker = WorkerThread(fetch_token, settings)
        self._workers.append(worker)

        def ok(token: str) -> None:
            if worker in self._workers:
                self._workers.remove(worker)
            if self._closing:
                return
            self._token = token
            self._token_key = self._make_token_key(settings)
            self.btn_token.setEnabled(True)
            self._set_token_status("Token：已获取", "ok")
            self._log("SUCCESS", "Token 获取成功")

        def err(err_info: Any) -> None:
            if worker in self._workers:
                self._workers.remove(worker)
            if self._closing:
                return
            exc = err_info[0] if isinstance(err_info, tuple) else err_info
            self.btn_token.setEnabled(True)
            self._set_token_status("Token：获取失败", "err")
            self._log("ERROR", f"Token 获取失败：{exc}")
            QMessageBox.critical(self, "Token 获取失败", str(exc))

        worker.finished_signal.connect(ok)
        worker.error_signal.connect(err)
        worker.start()

    # ------------------------------------------------------------------
    # 预览 / 下发
    # ------------------------------------------------------------------
    def _preview(self) -> None:
        self._sync_id_fields()
        settings = self._settings()
        try:
            form_data = self._get_form_data()
        except ValueError as exc:
            QMessageBox.critical(self, "错误", f"数据格式错误：\n{exc}")
            return
        errs = validate_data(form_data, settings)
        if errs:
            QMessageBox.critical(
                self, "数据不完整", "请先补充：\n" + "\n".join(errs)
            )
            return
        try:
            cid = int(str(self.ed_contract_id.text()).strip())
        except ValueError:
            QMessageBox.critical(self, "错误", "合同ID必须是数字")
            return

        net = settings["net"]
        classifications = ["01", "02"] if net == "both" else [net]
        chunks = []
        serial = DailySerial(self._store.state_path, persist=False)
        for cls in classifications:
            use_cid = cid if settings["push_type"] == "update" else gen_id19()
            payload = prepare_contract_payload(
                form_data,
                settings,
                cls,
                use_cid,
                new_ids=(settings["push_type"] == "add"),
                serial=serial,
            )
            chunks.append(
                f"===== 合同下发 payload（密级 {cls}，合同ID {use_cid}）=====\n"
                + json.dumps(payload, ensure_ascii=False, indent=2)
            )
            if settings["mode"] == "frame":
                frame_payload = prepare_frame_payload(
                    form_data,
                    settings,
                    use_cid,
                    new_ids=(settings["push_type"] == "add"),
                )
                chunks.append(
                    f"===== 框架协议下发 payload（密级 {cls}，合同ID {use_cid}）=====\n"
                    + json.dumps(frame_payload, ensure_ascii=False, indent=2)
                )

        dialog = QDialog(self)
        dialog.setWindowTitle("JSON 预览")
        dialog.resize(1000, 760)
        layout = QVBoxLayout(dialog)
        editor = QPlainTextEdit()
        editor.setReadOnly(True)
        editor.setFont(QFont("Consolas", 9))
        editor.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        editor.setPlainText("\n\n".join(chunks))
        layout.addWidget(editor, 1)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        close = QPushButton("关闭")
        close.clicked.connect(dialog.accept)
        buttons.addWidget(close)
        layout.addLayout(buttons)
        dialog.exec()

    def _set_running(self, running: bool) -> None:
        self._running = running
        self.btn_token.setEnabled(not running)
        self.btn_preview.setEnabled(not running)
        self.btn_push.setEnabled(not running)

    def _push(self) -> None:
        if self._running:
            return
        self._sync_id_fields()
        settings = self._settings()
        try:
            form_data = self._get_form_data()
        except ValueError as exc:
            QMessageBox.critical(self, "错误", f"数据格式错误：\n{exc}")
            return
        errs = validate_data(form_data, settings)
        if errs:
            QMessageBox.critical(
                self, "数据不完整", "请先补充：\n" + "\n".join(errs)
            )
            return
        try:
            base_cid = int(str(self.ed_contract_id.text()).strip())
        except ValueError:
            QMessageBox.critical(self, "错误", "合同ID必须是数字")
            return

        self._set_running(True)
        self._log(
            "INFO",
            f"开始下发：接口={settings['base_url']}，模式={settings['mode']}，"
            f"密级={settings['net']}，推送类型={settings['push_type']}",
        )

        # 用闭包引用 worker，让业务线程可以按级别输出日志
        def task() -> List[Tuple[str, int, bool, Any]]:
            return self._push_worker(
                settings, form_data, base_cid, worker.emit_log
            )

        worker = WorkerThread(task)
        self._workers.append(worker)
        worker.log_signal.connect(self._log)
        worker.finished_signal.connect(self._on_push_done)
        worker.error_signal.connect(self._on_push_error)
        worker.start()

    def _push_worker(
        self,
        settings: Dict[str, Any],
        form_data: Dict[str, Any],
        base_cid: int,
        emit_log: Callable[[str, str], None],
    ) -> List[Tuple[str, int, bool, Any]]:
        token = self._token
        if not token or self._token_key != self._make_token_key(settings):
            emit_log(
                "未获取 Token 或配置已变化，正在自动获取 Token...", "INFO"
            )
            token = fetch_token(settings)
            self._token = token
            self._token_key = self._make_token_key(settings)
        emit_log("Token 获取成功", "SUCCESS")

        net = settings["net"]
        classifications = ["01", "02"] if net == "both" else [net]
        results: List[Tuple[str, int, bool, Any]] = []
        serial = DailySerial(self._store.state_path)

        for cls in classifications:
            if settings["push_type"] == "update":
                cid = base_cid
                new_ids = False
            else:
                cid = gen_id19()
                new_ids = True
            payload = prepare_contract_payload(
                form_data, settings, cls, cid, new_ids, serial=serial
            )
            name = payload["pushData"]["contractMain"].get("contractName", "")
            code = payload["pushData"]["contractMain"].get("contractCode", "")
            emit_log(
                f"合同下发：密级={cls}，合同ID={cid}，合同编号={code}，"
                f"合同名称={name}，traceId={payload.get('traceId')}",
                "INFO",
            )
            status, text, data = post_json(
                settings["base_url"]
                + "/api/contract/interfacesNew/addOrUpdate",
                token,
                payload,
                settings["timeout"],
            )
            ok = is_success(data)
            results.append((f"合同({cls})", cid, ok, data))
            emit_log(
                f"合同下发响应：HTTP {status}，{text[:2000]}",
                "SUCCESS" if ok else "ERROR",
            )
            if not ok:
                emit_log(
                    f"合同下发失败原因：{result_detail(data)}", "ERROR"
                )

            if ok and settings["mode"] == "frame":
                time.sleep(1)
                frame_payload = prepare_frame_payload(
                    form_data, settings, cid, new_ids
                )
                emit_log(
                    f"框架协议下发：合同ID={cid}，"
                    f"traceId={frame_payload.get('traceId')}",
                    "INFO",
                )
                fstatus, ftext, fdata = post_json(
                    settings["base_url"]
                    + "/api/contract/interfacesNew/addOrUpdateFrame",
                    token,
                    frame_payload,
                    settings["timeout"],
                )
                fok = is_success(fdata)
                results.append((f"框架({cls})", cid, fok, fdata))
                emit_log(
                    f"框架协议响应：HTTP {fstatus}，{ftext[:2000]}",
                    "SUCCESS" if fok else "ERROR",
                )
                if not fok:
                    emit_log(
                        f"框架协议失败原因：{result_detail(fdata)}", "ERROR"
                    )
        return results

    def _prune_workers(self) -> None:
        self._workers = [
            worker for worker in self._workers if not worker.isFinished()
        ]

    def _on_push_done(self, results: List[Tuple[str, int, bool, Any]]) -> None:
        self._prune_workers()
        if self._closing:
            return
        self._set_running(False)
        if self._token:
            self._set_token_status("Token：已获取", "ok")
        summary = "\n".join(
            f"{label}，合同ID {cid}：{'成功' if ok else '失败'}"
            for label, cid, ok, _data in results
        )
        self._log("SUCCESS", "全部下发流程结束")
        QMessageBox.information(self, "下发完成", summary)
        self._set_status("下发完成")

    def _on_push_error(self, err_info: Any) -> None:
        self._prune_workers()
        if self._closing:
            return
        self._set_running(False)
        exc = err_info[0] if isinstance(err_info, tuple) else err_info
        tb = err_info[1] if isinstance(err_info, tuple) and len(err_info) > 1 else ""
        self._log("ERROR", f"下发异常：{exc}")
        if tb:
            self._log("ERROR", tb)
        if not self._token:
            self._set_token_status("Token：获取失败", "err")
        QMessageBox.critical(self, "下发失败", str(exc))
        self._set_status("下发失败")

    # ------------------------------------------------------------------
    # 配置保存 / 加载 / 默认
    # ------------------------------------------------------------------
    def _save_config(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self,
            "保存配置",
            "contract_client_config.json",
            "JSON 配置 (*.json);;所有文件 (*.*)",
        )
        if not path:
            return
        try:
            Path(path).write_text(
                json.dumps(
                    self._collect_config(), ensure_ascii=False, indent=2
                ),
                encoding="utf-8",
            )
            self._log("SUCCESS", f"配置已保存：{path}")
        except Exception as exc:
            QMessageBox.critical(self, "保存失败", str(exc))

    def _load_config(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "加载配置",
            "",
            "JSON 配置 (*.json);;所有文件 (*.*)",
        )
        if not path:
            return
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
            if not isinstance(data, dict):
                raise ValueError("配置文件必须是 JSON 对象")
            self._apply_config(data)
            self._log("SUCCESS", f"配置已加载：{path}")
        except Exception as exc:
            QMessageBox.critical(self, "加载失败", str(exc))

    def _add_final_acceptance_node(self) -> None:
        source = self.ed_progress.rows[0] if self.ed_progress.rows else {}
        completion_date = source.get("completionDate") or "2026-08-29"
        template = {
            "nodeName": "终验",
            "implementationDescription": "终验",
            "paymentTime": f"{completion_date} 00:00:00",
            "payType": "6",
            "isPay": "1",
            "isTarget": source.get("isTarget", "1"),
            "planAmount": 0.0,
            "proportion": 0.0,
            "partner": source.get("partner", ""),
            "partnerCode": source.get("partnerCode", ""),
            "partnerId": source.get("partnerId", ""),
            "partnerMasterDataId": source.get("partnerMasterDataId", ""),
            "timeReqLeft": source.get("timeReqLeft", "T0"),
            "timeReqRight": source.get("timeReqRight", "0"),
        }
        self.ed_progress.add_template_row(template, title="新增终验节点")

    def _reset_defaults(self) -> None:
        answer = QMessageBox.question(
            self,
            "确认",
            "恢复为脚本内置的默认数据？当前填写内容会丢失。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self._set_form_data(self._default_config)
        default_settings = self._default_config.get("settings") or {}
        default_cid = str(default_settings.get("contract_id") or "")
        if default_cid:
            self.ed_contract_id.setText(default_cid)
        self._sync_id_fields()
        self._log("SUCCESS", "已恢复默认数据")

    # ------------------------------------------------------------------
    # 生命周期
    # ------------------------------------------------------------------
    def showEvent(self, event) -> None:  # noqa: N802 - Qt 接口
        super().showEvent(event)
        if self._first_shown:
            return
        self._first_shown = True
        QTimer.singleShot(0, self._initialize_once)

    def _initialize_once(self) -> None:
        self._initialized = True
        if self._config_kind == "new":
            self._log(
                "SUCCESS", f"已自动加载配置：{self._config_source}"
            )
        elif self._config_kind == "legacy":
            try:
                self._store.save(self._collect_config())
            except Exception:
                pass
            self._log(
                "SUCCESS", f"已自动加载配置：{self._config_source}"
            )
        else:
            self._log(
                "INFO", "未找到配置文件，使用内置默认数据"
            )
        settings = self._settings()
        self._log(
            "INFO",
            f"当前设置：接口={settings['base_url']}，"
            f"模式={self.cmb_mode.currentText()}，"
            f"密级={self.cmb_net.currentText()}，"
            f"推送类型={self.cmb_push.currentText()}，"
            f"自动编号={self.chk_auto_code.isChecked()}，"
            f"自动命名={self.chk_auto_name.isChecked()}",
        )

    def on_close(self) -> None:
        self._closing = True
        if not self._initialized:
            return
        try:
            self._store.save(self._collect_config())
        except Exception:
            pass

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt 接口
        self.on_close()
        super().closeEvent(event)
