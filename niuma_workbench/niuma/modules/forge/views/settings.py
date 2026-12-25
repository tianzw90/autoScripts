"""设置页：模型网关、内置 MCP Server、全局快捷键与关于。"""

from __future__ import annotations

import random
import string
import time
from typing import Any, Dict, List, Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from niuma.modules.forge.views.common import (
    apply_tag_style,
    clear_layout,
    danger_button,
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
from niuma.version import APP_NAME, APP_VERSION


def _new_profile_id() -> str:
    base36 = ""
    value = int(time.time() * 1000)
    digits = "0123456789abcdefghijklmnopqrstuvwxyz"
    while value > 0:
        value, rem = divmod(value, 36)
        base36 = digits[rem] + base36
    suffix = "".join(random.choices(string.ascii_lowercase + string.digits, k=6))
    return f"m-{base36}-{suffix}"


class SettingsPage(QWidget):
    """模型配置 / MCP 服务 / 全局快捷键 / 关于。"""

    def __init__(self, module: Any, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.module = module
        self._workers: List[Any] = []
        self._profiles_data: List[Dict[str, Any]] = []
        self._profile_rows: List[Dict[str, Any]] = []
        self._test_results: Dict[str, Dict[str, Any]] = {}
        self._fast_id = ""
        self._strong_id = ""
        self._build_ui()
        self.module.settings_changed.connect(self._sync_from_settings)
        self.module.mcp_status_changed.connect(self._update_mcp_status)

    # ------------------------------------------------------------------
    # 界面
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(10)

        header = QVBoxLayout()
        header.setSpacing(2)
        title = QLabel("设置")
        title.setStyleSheet("font-size: 15pt; font-weight: 700;")
        header.addWidget(title)
        header.addWidget(muted_label("模型网关、内置 MCP 服务、全局快捷键与界面偏好"))
        outer.addLayout(header)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        host = QWidget()
        host_layout = QVBoxLayout(host)
        host_layout.setContentsMargins(0, 0, 6, 0)
        host_layout.setSpacing(10)

        host_layout.addWidget(self._build_llm_card())
        host_layout.addWidget(self._build_mcp_card())
        host_layout.addWidget(self._build_shortcut_card())
        host_layout.addWidget(self._build_about_card())
        host_layout.addStretch(1)
        scroll.setWidget(host)
        outer.addWidget(scroll, 1)

    def _build_llm_card(self) -> QWidget:
        card, layout = make_card((16, 14, 16, 14), 10)
        header = QHBoxLayout()
        header.addWidget(section_title("模型网关（OpenAI 兼容）"))
        header.addStretch(1)
        btn_add = primary_button("新增模型配置")
        btn_add.clicked.connect(self._add_profile)
        header.addWidget(btn_add)
        layout.addLayout(header)
        layout.addWidget(
            muted_label(
                "快模型用于口语澄清与踩坑提炼，强模型用于 Spec 编译与研发提示词装配。baseUrl 填到版本路径即可"
                "（如 https://api.openai.com/v1），系统会自动拼接 /chat/completions；本地部署无鉴权时 API Key 可留空。"
                "API Key 统一保存在「公共配置」中，此处修改会同步写入，也可在「公共配置」模块中直接修改。"
            )
        )

        self.lbl_no_profiles = muted_label("尚未配置任何模型，点击右上角「新增模型配置」开始")
        self.lbl_no_profiles.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.lbl_no_profiles)

        self._profiles_layout = QVBoxLayout()
        self._profiles_layout.setSpacing(10)
        layout.addLayout(self._profiles_layout)

        # 角色映射
        self._roles_widget = QFrame()
        self._roles_widget.setStyleSheet(
            "QFrame { background-color: #052858; border: 1px solid #1B4C7E; border-radius: 9px; }"
            " QLabel { border: none; background: transparent; }"
        )
        roles_layout = QGridLayout(self._roles_widget)
        roles_layout.setContentsMargins(14, 10, 14, 10)
        roles_layout.setHorizontalSpacing(16)
        roles_layout.setVerticalSpacing(6)
        roles_layout.addWidget(wrap_label("快模型（口语澄清 / 踩坑提炼）", bold=True), 0, 0)
        roles_layout.addWidget(wrap_label("强模型（Spec 编译 / 研发提示词装配）", bold=True), 0, 1)
        self.cb_fast = QComboBox()
        self.cb_strong = QComboBox()
        roles_layout.addWidget(self.cb_fast, 1, 0)
        roles_layout.addWidget(self.cb_strong, 1, 1)
        roles_layout.addWidget(muted_label("若角色未指定，将自动回退使用列表中的第一个配置。"), 2, 0, 1, 2)
        layout.addWidget(self._roles_widget)

        save_row = QHBoxLayout()
        save_row.addStretch(1)
        self.btn_save_model = primary_button("保存模型配置")
        self.btn_save_model.clicked.connect(self._save_llm)
        save_row.addWidget(self.btn_save_model)
        layout.addLayout(save_row)
        return card

    def _build_mcp_card(self) -> QWidget:
        card, layout = make_card((16, 14, 16, 14), 8)
        layout.addWidget(section_title("内置本地 MCP Server"))
        status_row = QHBoxLayout()
        status_row.setSpacing(8)
        status_row.addWidget(muted_label("服务仅监听 127.0.0.1，绝不对局域网 / 公网开放。当前状态：", wrap=False))
        self.lbl_mcp_status = tag_label("未运行", "danger")
        status_row.addWidget(self.lbl_mcp_status)
        status_row.addStretch(1)
        layout.addLayout(status_row)
        self.lbl_mcp_error = wrap_label("", color=RED)
        self.lbl_mcp_error.setVisible(False)
        layout.addWidget(self.lbl_mcp_error)
        row = QHBoxLayout()
        row.setSpacing(12)
        port_box = QVBoxLayout()
        port_box.setSpacing(4)
        port_box.addWidget(wrap_label("监听端口", bold=True))
        self.sp_mcp_port = QSpinBox()
        self.sp_mcp_port.setRange(1024, 65535)
        self.sp_mcp_port.setValue(17890)
        self.sp_mcp_port.setFixedWidth(150)
        port_box.addWidget(self.sp_mcp_port)
        row.addLayout(port_box)
        self.btn_save_mcp = primary_button("保存并重启 MCP 服务")
        self.btn_save_mcp.clicked.connect(self._save_mcp)
        row.addWidget(self.btn_save_mcp, 0, Qt.AlignmentFlag.AlignBottom)
        row.addStretch(1)
        layout.addLayout(row)
        return card

    def _build_shortcut_card(self) -> QWidget:
        card, layout = make_card((16, 14, 16, 14), 8)
        layout.addWidget(section_title("系统托盘与全局快捷键"))
        layout.addWidget(
            muted_label(
                "关闭主窗口时应用驻留系统托盘。全局快捷键在任意办公软件下按下可立即唤起并置顶窗口进入业务转译工坊，"
                "若剪贴板中有文本可一键填入。"
            )
        )
        row = QHBoxLayout()
        row.setSpacing(16)
        enable_box = QVBoxLayout()
        enable_box.setSpacing(4)
        enable_box.addWidget(wrap_label("启用全局快捷键", bold=True))
        self.chk_shortcut = QCheckBox("开启")
        self.chk_shortcut.toggled.connect(lambda checked: self.ed_accelerator.setEnabled(checked))
        enable_box.addWidget(self.chk_shortcut)
        row.addLayout(enable_box)

        acc_box = QVBoxLayout()
        acc_box.setSpacing(4)
        acc_box.addWidget(wrap_label("快捷键（Electron Accelerator 格式）", bold=True))
        self.ed_accelerator = QLineEdit()
        self.ed_accelerator.setPlaceholderText("Alt+Shift+P")
        self.ed_accelerator.setFixedWidth(200)
        acc_box.addWidget(self.ed_accelerator)
        row.addLayout(acc_box)

        self.btn_save_shortcut = primary_button("保存快捷键")
        self.btn_save_shortcut.clicked.connect(self._save_shortcut)
        row.addWidget(self.btn_save_shortcut, 0, Qt.AlignmentFlag.AlignBottom)
        row.addStretch(1)
        layout.addLayout(row)
        return card

    def _build_about_card(self) -> QWidget:
        card, layout = make_card((16, 14, 16, 14), 6)
        layout.addWidget(section_title("关于提示词工坊（ContextForge Desktop 融合版）"))
        layout.addWidget(
            muted_label(
                f"本地优先 · 内置于{APP_NAME} v{APP_VERSION} · 数据存储于 ~/.niuma_workbench/forge/forge.db"
                "（SQLite，WAL 模式）。所有仓库规则、业务规范单与模型配置均保存在本地，不上传任何云端服务。"
            )
        )
        return card

    # ------------------------------------------------------------------
    # 同步数据
    # ------------------------------------------------------------------
    def on_show(self) -> None:
        self.module.refresh_settings()
        self._sync_from_settings()

    def _sync_from_settings(self) -> None:
        settings = self.module.settings
        llm = settings.get("llm") or {}
        self._profiles_data = [dict(p) for p in (llm.get("profiles") or []) if isinstance(p, dict)]
        self._fast_id = llm.get("fastProfileId") or ""
        self._strong_id = llm.get("strongProfileId") or ""
        self._render_profiles()
        self.sp_mcp_port.setValue(int((settings.get("mcp") or {}).get("port") or 17890))
        shortcut = settings.get("shortcut") or {}
        self.chk_shortcut.setChecked(bool(shortcut.get("enabled", True)))
        self.ed_accelerator.setText(str(shortcut.get("accelerator") or ""))
        self.ed_accelerator.setEnabled(self.chk_shortcut.isChecked())
        self._update_mcp_status()

    def _collect_profiles(self) -> List[Dict[str, Any]]:
        result: List[Dict[str, Any]] = []
        for row in self._profile_rows:
            result.append(
                {
                    "id": row["id"],
                    "name": row["name"].text(),
                    "baseUrl": row["baseUrl"].text(),
                    "apiKey": row["apiKey"].text(),
                    "modelName": row["modelName"].text(),
                    "temperature": round(float(row["temperature"].value()), 2),
                    "timeoutMs": int(row["timeout"].value()),
                }
            )
        return result

    def _collect_into_data(self) -> None:
        if self._profile_rows:
            self._profiles_data = self._collect_profiles()
        self._fast_id = self.cb_fast.currentData() or ""
        self._strong_id = self.cb_strong.currentData() or ""

    def _profile_label(self, profile: Dict[str, Any]) -> str:
        name = profile.get("name") or "未命名"
        model = profile.get("modelName")
        return f"{name}（{model}）" if model else name

    def _render_profiles(self) -> None:
        clear_layout(self._profiles_layout)
        self._profile_rows = []
        has_profiles = bool(self._profiles_data)
        self.lbl_no_profiles.setVisible(not has_profiles)
        self._roles_widget.setVisible(has_profiles)

        for profile in self._profiles_data:
            self._profiles_layout.addWidget(self._make_profile_card(profile))

        # 角色下拉框
        for combo in (self.cb_fast, self.cb_strong):
            combo.blockSignals(True)
            combo.clear()
            combo.addItem("（未指定，回退第一个配置）", "")
            for profile in self._profiles_data:
                combo.addItem(self._profile_label(profile), profile.get("id") or "")
            combo.blockSignals(False)
        idx_fast = self.cb_fast.findData(self._fast_id)
        self.cb_fast.setCurrentIndex(idx_fast if idx_fast >= 0 else 0)
        idx_strong = self.cb_strong.findData(self._strong_id)
        self.cb_strong.setCurrentIndex(idx_strong if idx_strong >= 0 else 0)

    def _make_profile_card(self, profile: Dict[str, Any]) -> QFrame:
        card = QFrame()
        card.setStyleSheet(
            "QFrame { background-color: #031F4C; border: 1px solid #1B4C7E; border-radius: 9px; }"
            " QLabel { border: none; background: transparent; }"
        )
        grid = QGridLayout(card)
        grid.setContentsMargins(14, 12, 14, 12)
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(8)

        ed_name = QLineEdit(profile.get("name", ""))
        ed_name.setPlaceholderText("例如：内网 Qwen 32B")
        ed_model = QLineEdit(profile.get("modelName", ""))
        ed_model.setPlaceholderText("例如：qwen2.5-32b-instruct / gpt-4o-mini")
        ed_base = QLineEdit(profile.get("baseUrl", ""))
        ed_base.setPlaceholderText("https://api.openai.com/v1")
        ed_key = QLineEdit(profile.get("apiKey", ""))
        ed_key.setEchoMode(QLineEdit.EchoMode.Password)
        ed_key.setPlaceholderText("sk-...（本地无鉴权可留空）")
        btn_toggle_key = QPushButton("显示")
        btn_toggle_key.setFixedWidth(56)

        def _toggle_key() -> None:
            if ed_key.echoMode() == QLineEdit.EchoMode.Password:
                ed_key.setEchoMode(QLineEdit.EchoMode.Normal)
                btn_toggle_key.setText("隐藏")
            else:
                ed_key.setEchoMode(QLineEdit.EchoMode.Password)
                btn_toggle_key.setText("显示")

        btn_toggle_key.clicked.connect(_toggle_key)

        key_row = QWidget()
        key_layout = QHBoxLayout(key_row)
        key_layout.setContentsMargins(0, 0, 0, 0)
        key_layout.setSpacing(6)
        key_layout.addWidget(ed_key, 1)
        key_layout.addWidget(btn_toggle_key)

        sp_temp = QDoubleSpinBox()
        sp_temp.setRange(0.0, 2.0)
        sp_temp.setSingleStep(0.1)
        sp_temp.setDecimals(2)
        sp_temp.setValue(float(profile.get("temperature", 0.2) or 0.2))
        sp_temp.setFixedWidth(110)
        sp_timeout = QSpinBox()
        sp_timeout.setRange(5000, 300000)
        sp_timeout.setSingleStep(5000)
        sp_timeout.setValue(int(profile.get("timeoutMs", 60000) or 60000))
        sp_timeout.setFixedWidth(140)

        grid.addLayout(self._labeled_box("配置名称", ed_name), 0, 0)
        grid.addLayout(self._labeled_box("模型名称（model）", ed_model), 0, 1)
        grid.addLayout(self._labeled_box("API 地址（baseUrl）", ed_base), 1, 0)
        grid.addLayout(self._labeled_box("API Key", key_row), 1, 1)

        params_row = QHBoxLayout()
        params_row.setSpacing(12)
        params_row.addLayout(self._labeled_box("温度 temperature", sp_temp))
        params_row.addLayout(self._labeled_box("超时（ms）", sp_timeout))
        params_row.addStretch(1)
        grid.addLayout(params_row, 2, 0)

        profile_id = profile.get("id") or _new_profile_id()
        row_data: Dict[str, Any] = {
            "id": profile_id,
            "name": ed_name,
            "modelName": ed_model,
            "baseUrl": ed_base,
            "apiKey": ed_key,
            "temperature": sp_temp,
            "timeout": sp_timeout,
            "result": QLabel(""),
            "test_btn": None,
        }

        actions_row = QHBoxLayout()
        actions_row.setSpacing(6)
        btn_test = QPushButton("测试连通性")
        btn_test.clicked.connect(lambda _=False, pid=profile_id: self._test_profile(pid))
        btn_delete = danger_button("删除")
        btn_delete.clicked.connect(lambda _=False, pid=profile_id: self._remove_profile(pid))
        actions_row.addStretch(1)
        actions_row.addWidget(btn_test)
        actions_row.addWidget(btn_delete)
        grid.addLayout(actions_row, 2, 1, Qt.AlignmentFlag.AlignBottom)
        row_data["test_btn"] = btn_test

        lbl_result = row_data["result"]
        lbl_result.setWordWrap(True)
        self._apply_test_result_label(lbl_result, self._test_results.get(profile_id))
        grid.addWidget(lbl_result, 3, 0, 1, 2)

        self._profile_rows.append(row_data)
        return card

    @staticmethod
    def _labeled_box(label_text: str, widget: QWidget) -> QVBoxLayout:
        box = QVBoxLayout()
        box.setSpacing(3)
        box.addWidget(wrap_label(label_text, bold=True))
        box.addWidget(widget)
        return box

    def _apply_test_result_label(self, label: QLabel, result: Optional[Dict[str, Any]]) -> None:
        if not result:
            label.setText("")
            label.setVisible(False)
            return
        label.setVisible(True)
        if result.get("testing"):
            label.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 8.5pt;")
            label.setText("正在测试连通性…")
            return
        if result.get("ok"):
            text = f"连接成功 · 延迟 {result.get('latencyMs', 0)} ms · {result.get('message', '')}"
            if result.get("replySnippet"):
                text += f" · 回复：{result['replySnippet']}"
            label.setStyleSheet(f"color: {GREEN}; font-size: 8.5pt; font-weight: 600;")
            label.setText(text)
        else:
            label.setStyleSheet(f"color: {RED}; font-size: 8.5pt; font-weight: 600;")
            label.setText(f"连接失败 · {result.get('message', '')}")

    # ------------------------------------------------------------------
    # 模型配置操作
    # ------------------------------------------------------------------
    def _add_profile(self) -> None:
        self._collect_into_data()
        self._profiles_data.append(
            {
                "id": _new_profile_id(),
                "name": "新模型配置",
                "baseUrl": "https://api.openai.com/v1",
                "apiKey": "",
                "modelName": "",
                "temperature": 0.2,
                "timeoutMs": 60000,
            }
        )
        self._render_profiles()

    def _remove_profile(self, profile_id: str) -> None:
        self._collect_into_data()
        self._profiles_data = [p for p in self._profiles_data if p.get("id") != profile_id]
        if self._fast_id == profile_id:
            self._fast_id = ""
        if self._strong_id == profile_id:
            self._strong_id = ""
        self._test_results.pop(profile_id, None)
        self._render_profiles()

    def _test_profile(self, profile_id: str) -> None:
        row = next((r for r in self._profile_rows if r["id"] == profile_id), None)
        if row is None:
            return
        profile = {
            "id": profile_id,
            "name": row["name"].text(),
            "baseUrl": row["baseUrl"].text(),
            "apiKey": row["apiKey"].text(),
            "modelName": row["modelName"].text(),
            "temperature": float(row["temperature"].value()),
            "timeoutMs": int(row["timeout"].value()),
        }
        if not profile["baseUrl"].strip() or not profile["modelName"].strip():
            QMessageBox.warning(self, "提示", "请先填写 baseUrl 与模型名称再测试连通性")
            return
        self._test_results[profile_id] = {"ok": False, "latencyMs": 0, "message": "正在测试连通性…", "testing": True}
        self._apply_test_result_label(row["result"], self._test_results[profile_id])
        row["test_btn"].setEnabled(False)
        gateway = self.module.gateway
        run_worker(
            self,
            lambda: gateway.test_model(profile),
            lambda result, pid=profile_id: self._on_test_done(pid, result),
            lambda exc, pid=profile_id: self._on_test_done(pid, {"ok": False, "latencyMs": 0, "message": error_text(exc)}),
        )

    def _on_test_done(self, profile_id: str, result: Dict[str, Any]) -> None:
        self._test_results[profile_id] = result
        row = next((r for r in self._profile_rows if r["id"] == profile_id), None)
        if row is None:
            return
        row["test_btn"].setEnabled(True)
        self._apply_test_result_label(row["result"], result)

    def _save_llm(self) -> None:
        profiles = self._collect_profiles()
        fast_id = self.cb_fast.currentData() or ""
        strong_id = self.cb_strong.currentData() or ""
        self.module.save_settings(
            {"llm": {"profiles": profiles, "fastProfileId": fast_id, "strongProfileId": strong_id}}
        )
        self.module.notify("SUCCESS", "模型配置已保存")

    # ------------------------------------------------------------------
    # MCP 服务
    # ------------------------------------------------------------------
    def _update_mcp_status(self) -> None:
        status = self.module.mcp_status or {}
        running = bool(status.get("running"))
        if running:
            self.lbl_mcp_status.setText(f"运行中 · {status.get('endpoint', '')}")
            apply_tag_style(self.lbl_mcp_status, "success")
        else:
            self.lbl_mcp_status.setText("未运行")
            apply_tag_style(self.lbl_mcp_status, "danger")
        error = status.get("error")
        if error:
            self.lbl_mcp_error.setText(str(error))
            self.lbl_mcp_error.setVisible(True)
        else:
            self.lbl_mcp_error.setVisible(False)

    def _save_mcp(self) -> None:
        port = int(self.sp_mcp_port.value())
        self.btn_save_mcp.setEnabled(False)
        self.btn_save_mcp.setText("正在重启…")
        try:
            status = self.module.restart_mcp(port)
        finally:
            self.btn_save_mcp.setEnabled(True)
            self.btn_save_mcp.setText("保存并重启 MCP 服务")
        self._update_mcp_status()
        if status.get("running"):
            self.module.notify("SUCCESS", f"MCP 服务已重启并监听 127.0.0.1:{port}")
        else:
            self.module.notify("ERROR", f"MCP 服务启动失败：{status.get('error') or '未知错误'}")

    # ------------------------------------------------------------------
    # 全局快捷键
    # ------------------------------------------------------------------
    def _save_shortcut(self) -> None:
        enabled = self.chk_shortcut.isChecked()
        accelerator = self.ed_accelerator.text().strip()
        self.module.save_settings({"shortcut": {"enabled": enabled, "accelerator": accelerator}})
        ok, error = self.module.apply_hotkey()
        if ok:
            self.module.notify(
                "SUCCESS", "快捷键配置已保存（格式示例：Alt+Shift+P；若被占用可能注册失败）"
            )
        else:
            QMessageBox.warning(self, "快捷键注册失败", error)
