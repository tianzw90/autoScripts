"""公共配置模块：把知识库、GitLab 与 AI API Key 抽成一份共享配置供各模块读取。"""

from __future__ import annotations

from typing import Callable, Dict, Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from niuma.services.shared_config import SharedConfigStore, get_shared_config
from niuma.ui.theme import TEXT_MUTED, mark_kind


LogFn = Callable[[str, str], None]


class AppConfigModule(QWidget):
    """公共配置页：知识库（Confluence）/ GitLab / AI API Key。"""

    def __init__(
        self,
        log_fn: LogFn,
        parent: Optional[QWidget] = None,
        store: Optional[SharedConfigStore] = None,
    ) -> None:
        super().__init__(parent)
        self.log_fn = log_fn
        self._store = store or get_shared_config()
        self._build_ui()
        self._load_to_ui()

    # ------------------------------------------------------------------
    # 界面
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(10)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        host = QWidget()
        host_layout = QVBoxLayout(host)
        host_layout.setContentsMargins(0, 0, 6, 0)
        host_layout.setSpacing(10)

        host_layout.addWidget(self._build_confluence_card())
        host_layout.addWidget(self._build_gitlab_card())
        host_layout.addWidget(self._build_ai_card())

        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.btn_save = QPushButton("保存配置")
        mark_kind(self.btn_save, "primary")
        self.btn_save.clicked.connect(self._save)
        actions.addWidget(self.btn_save)
        self.lbl_status = QLabel("")
        self.lbl_status.setObjectName("muted")
        actions.addWidget(self.lbl_status)
        actions.addStretch(1)
        self.lbl_path = QLabel(f"配置文件：{self._store.path}")
        self.lbl_path.setObjectName("muted")
        self.lbl_path.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        actions.addWidget(self.lbl_path)
        host_layout.addLayout(actions)
        host_layout.addStretch(1)

        scroll.setWidget(host)
        outer.addWidget(scroll, 1)

    @staticmethod
    def _card(title: str, hint: str) -> tuple[QFrame, QVBoxLayout]:
        card = QFrame()
        card.setObjectName("card")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(8)
        title_label = QLabel(title)
        title_label.setObjectName("summaryLabel")
        layout.addWidget(title_label)
        hint_label = QLabel(hint)
        hint_label.setObjectName("muted")
        hint_label.setWordWrap(True)
        layout.addWidget(hint_label)
        return card, layout

    def _token_row(
        self, edit: QLineEdit, toggle_checkbox: QCheckBox
    ) -> QWidget:
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        layout.addWidget(edit, 1)
        layout.addWidget(toggle_checkbox)
        toggle_checkbox.toggled.connect(
            lambda checked, ed=edit: ed.setEchoMode(
                QLineEdit.EchoMode.Normal if checked else QLineEdit.EchoMode.Password
            )
        )
        return row

    def _build_confluence_card(self) -> QWidget:
        card, layout = self._card(
            "知识库（Confluence）",
            "知识库地址与访问 Token，供「知识库发布」模块读取。",
        )
        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(8)

        self.ed_confluence_url = QLineEdit()
        self.ed_confluence_url.setPlaceholderText("http://confluence.example.com")
        self.ed_confluence_token = QLineEdit()
        self.ed_confluence_token.setEchoMode(QLineEdit.EchoMode.Password)
        self.ed_confluence_token.setPlaceholderText("知识库 Token")
        self.chk_confluence_token = QCheckBox("显示")

        grid.addWidget(QLabel("知识库地址"), 0, 0)
        grid.addWidget(self.ed_confluence_url, 0, 1, 1, 3)
        grid.addWidget(QLabel("Token"), 1, 0)
        grid.addWidget(
            self._token_row(self.ed_confluence_token, self.chk_confluence_token),
            1,
            1,
            1,
            3,
        )
        grid.setColumnStretch(1, 1)
        layout.addLayout(grid)
        return card

    def _build_gitlab_card(self) -> QWidget:
        card, layout = self._card(
            "GitLab",
            "GitLab 地址、Token 与默认项目，供「知识库发布」「版本 Issue 汇总」模块读取。",
        )
        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(8)

        self.ed_gitlab_url = QLineEdit()
        self.ed_gitlab_url.setPlaceholderText("https://gitlab.example.com")
        self.ed_gitlab_token = QLineEdit()
        self.ed_gitlab_token.setEchoMode(QLineEdit.EchoMode.Password)
        self.ed_gitlab_token.setPlaceholderText("GitLab Token")
        self.chk_gitlab_token = QCheckBox("显示")
        self.ed_gitlab_project = QLineEdit()
        self.ed_gitlab_project.setPlaceholderText("group/project")

        grid.addWidget(QLabel("GitLab 地址"), 0, 0)
        grid.addWidget(self.ed_gitlab_url, 0, 1, 1, 3)
        grid.addWidget(QLabel("Token"), 1, 0)
        grid.addWidget(
            self._token_row(self.ed_gitlab_token, self.chk_gitlab_token),
            1,
            1,
            1,
            3,
        )
        grid.addWidget(QLabel("默认项目"), 2, 0)
        grid.addWidget(self.ed_gitlab_project, 2, 1, 1, 3)
        grid.setColumnStretch(1, 1)
        layout.addLayout(grid)
        return card

    def _build_ai_card(self) -> QWidget:
        card, layout = self._card(
            "AI 模型（API Key）",
            "AI 接口的 API Key，供「提示词工坊」等调用模型的模块读取；接口地址与模型名称在各模块内配置。",
        )
        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(8)

        self.ed_ai_api_key = QLineEdit()
        self.ed_ai_api_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.ed_ai_api_key.setPlaceholderText("sk-...")
        self.chk_ai_api_key = QCheckBox("显示")

        grid.addWidget(QLabel("AI API Key"), 0, 0)
        grid.addWidget(
            self._token_row(self.ed_ai_api_key, self.chk_ai_api_key),
            0,
            1,
            1,
            3,
        )
        grid.setColumnStretch(1, 1)
        layout.addLayout(grid)
        return card

    # ------------------------------------------------------------------
    # 数据读写
    # ------------------------------------------------------------------
    def _load_to_ui(self) -> None:
        self._store.reload()
        confluence: Dict[str, object] = self._store.section("confluence")
        gitlab: Dict[str, object] = self._store.section("gitlab")
        ai: Dict[str, object] = self._store.section("ai")

        self.ed_confluence_url.setText(str(confluence.get("url") or ""))
        self.ed_confluence_token.setText(str(confluence.get("token") or ""))
        self.ed_gitlab_url.setText(str(gitlab.get("url") or ""))
        self.ed_gitlab_token.setText(str(gitlab.get("token") or ""))
        self.ed_gitlab_project.setText(str(gitlab.get("project") or ""))
        self.ed_ai_api_key.setText(str(ai.get("api_key") or ""))

    def _save(self) -> bool:
        confluence_url = self.ed_confluence_url.text().strip()
        gitlab_url = self.ed_gitlab_url.text().strip()
        for label, url in (
            ("知识库地址", confluence_url),
            ("GitLab 地址", gitlab_url),
        ):
            if url and not url.startswith(("http://", "https://")):
                QMessageBox.warning(
                    self, "提示", f"{label}需要以 http:// 或 https:// 开头"
                )
                return False

        self._store.section("confluence").update(
            {
                "url": confluence_url,
                "token": self.ed_confluence_token.text().strip(),
            }
        )
        self._store.section("gitlab").update(
            {
                "url": gitlab_url,
                "token": self.ed_gitlab_token.text().strip(),
                "project": self.ed_gitlab_project.text().strip(),
            }
        )
        self._store.section("ai")["api_key"] = self.ed_ai_api_key.text().strip()
        try:
            self._store.save()
        except OSError as exc:
            QMessageBox.critical(self, "保存失败", str(exc))
            return False
        self._log("SUCCESS", f"公共配置已保存：{self._store.path}")
        self.lbl_status.setText("配置已保存，各模块已同步")
        return True

    def showEvent(self, event) -> None:  # noqa: N802 - Qt 接口
        super().showEvent(event)
        self._load_to_ui()
        self.lbl_status.setText("")

    def _log(self, level: str, message: str) -> None:
        try:
            self.log_fn(level, message)
        except Exception:
            pass
