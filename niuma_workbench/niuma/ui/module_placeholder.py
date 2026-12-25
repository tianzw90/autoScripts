"""尚未迁移完成的模块占位页。"""

from __future__ import annotations

from typing import Iterable, Optional

from PySide6.QtWidgets import (
    QGroupBox,
    QLabel,
    QVBoxLayout,
    QWidget,
)

from niuma.ui.theme import GOLD, TEXT_MUTED


class ModulePlaceholder(QWidget):
    """展示模块名称、规划能力与迁移状态。"""

    def __init__(
        self,
        title: str,
        description: str,
        features: Iterable[str] = (),
        log_fn: Optional[object] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._title = title
        self._description = description
        self._features = list(features)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.setSpacing(14)

        title_label = QLabel(title)
        title_label.setObjectName("sectionTitle")
        title_label.setStyleSheet("font-size: 22px; font-weight: 700;")
        layout.addWidget(title_label)

        desc_label = QLabel(description)
        desc_label.setObjectName("brandSubtitle")
        desc_label.setWordWrap(True)
        layout.addWidget(desc_label)

        status = QLabel("● 模块迁移中，当前版本暂未开放")
        status.setStyleSheet(f"color: {GOLD}; font-weight: 600;")
        layout.addWidget(status)

        if self._features:
            box = QGroupBox("规划能力")
            box_layout = QVBoxLayout(box)
            box_layout.setContentsMargins(16, 18, 16, 14)
            box_layout.setSpacing(8)
            for feature in self._features:
                item = QLabel(f"·  {feature}")
                item.setObjectName("brandSubtitle")
                item.setWordWrap(True)
                box_layout.addWidget(item)
            layout.addWidget(box)

        hint = QLabel(
            "该模块正在按统一 PySide6 单窗口方案重写，完成后会直接出现在左侧导航中。"
        )
        hint.setStyleSheet(f"color: {TEXT_MUTED};")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        layout.addStretch(1)
