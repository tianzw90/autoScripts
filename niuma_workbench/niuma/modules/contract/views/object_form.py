"""数据驱动的单对象表单：按配置 key 自动生成标签与输入控件。"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QGridLayout,
    QLabel,
    QLineEdit,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from niuma.modules.contract.constants import LABELS
from niuma.ui.theme import BORDER


class ObjectForm(QWidget):
    """单对象表单，支持分组卡片、枚举下拉与按样本类型回写。"""

    def __init__(
        self,
        data: Dict[str, Any],
        choices: Optional[Dict[str, List[Tuple[str, str]]]] = None,
        label_overrides: Optional[Dict[str, str]] = None,
        groups: Optional[List[Tuple[str, List[str]]]] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.original = dict(data)
        self.choices = choices or {}
        self.label_overrides = label_overrides or {}
        self.groups = groups
        self.vars: Dict[str, Any] = {}
        self.samples: Dict[str, Any] = {}
        self.choice_maps: Dict[str, Dict[str, str]] = {}
        self.choice_revs: Dict[str, Dict[str, str]] = {}

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.inner = QWidget()
        self.inner_layout = QVBoxLayout(self.inner)
        self.inner_layout.setContentsMargins(0, 0, 0, 0)
        self.inner_layout.setSpacing(10)
        self.inner_layout.addStretch(1)
        self.scroll.setWidget(self.inner)
        outer.addWidget(self.scroll)

        self._build()

    def _label(self, key: str) -> str:
        return self.label_overrides.get(key, LABELS.get(key, key))

    def _build(self) -> None:
        if self.groups:
            used = set()
            for title, keys in self.groups:
                valid = [
                    key for key in keys
                    if key in self.original and key not in used
                ]
                if not valid:
                    continue
                used.update(valid)
                self._add_card(title, valid)
            leftovers = [k for k in self.original if k not in used]
            if leftovers:
                self._add_card("其他", leftovers)
        else:
            self._add_card("", list(self.original.keys()))

    def _add_card(self, title: str, keys: List[str]) -> None:
        card = QFrame()
        card.setObjectName("card")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(18, 14, 18, 16)
        layout.setSpacing(8)

        if title:
            header = QLabel(title)
            header.setStyleSheet("font-weight: 700; font-size: 11pt;")
            layout.addWidget(header)
            line = QFrame()
            line.setFixedHeight(1)
            line.setStyleSheet(f"background: {BORDER};")
            layout.addWidget(line)

        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(6)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 1)
        self._build_fields(grid, keys)
        layout.addLayout(grid)
        self.inner_layout.insertWidget(self.inner_layout.count() - 1, card)

    def _build_fields(self, grid: QGridLayout, keys: List[str]) -> None:
        for index, key in enumerate(keys):
            row = index // 2
            col = (index % 2) * 2
            value = self.original.get(key)
            self.samples[key] = value

            label = QLabel(self._label(key))
            label.setObjectName("muted")
            label.setAlignment(
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
            )
            grid.addWidget(label, row, col)

            options = self.choices.get(key)
            if options:
                disp_to_val = {display: value_ for display, value_ in options}
                val_to_disp = {value_: display for display, value_ in options}
                value_text = "" if value is None else str(value)
                if value is not None and value_text not in val_to_disp:
                    val_to_disp[value_text] = value_text
                    disp_to_val[value_text] = value_text
                combo = QComboBox()
                for display, option_value in disp_to_val.items():
                    combo.addItem(display, option_value)
                display = val_to_disp.get(value_text, value_text)
                index_ = combo.findText(display)
                if index_ >= 0:
                    combo.setCurrentIndex(index_)
                self.choice_maps[key] = disp_to_val
                self.choice_revs[key] = val_to_disp
                widget: QWidget = combo
            else:
                line = QLineEdit()
                line.setText("" if value is None else str(value))
                if key in ("background", "propertyRightsClause", "downLoadUrl"):
                    line.setMinimumWidth(360)
                widget = line
            widget.setEnabled(True)
            grid.addWidget(widget, row, col + 1)
            self.vars[key] = widget

    def get_data(self) -> Dict[str, Any]:
        result: Dict[str, Any] = {}
        for key in self.original.keys():
            widget = self.vars.get(key)
            if widget is None:
                continue
            raw = (
                widget.currentText().strip()
                if isinstance(widget, QComboBox)
                else widget.text().strip()
            )
            if key in self.choice_maps:
                if isinstance(widget, QComboBox):
                    value = widget.currentData()
                    result[key] = value if value is not None else raw
                else:
                    result[key] = self.choice_maps[key].get(raw, raw)
                continue
            sample = self.samples.get(key)
            try:
                if isinstance(sample, bool):
                    result[key] = raw in ("1", "true", "True", "是")
                elif isinstance(sample, int) and not isinstance(sample, bool):
                    result[key] = None if raw == "" else int(float(raw))
                elif isinstance(sample, float):
                    result[key] = None if raw == "" else float(raw)
                else:
                    result[key] = raw
            except ValueError as exc:
                raise ValueError(
                    f"{self._label(key)} 需要数字，当前值：{raw}"
                ) from exc
        return result

    def set_data(self, data: Dict[str, Any]) -> None:
        for key, widget in self.vars.items():
            if key not in data:
                continue
            value = data[key]
            if isinstance(widget, QComboBox):
                text = "" if value is None else str(value)
                index_ = widget.findData(value if value is not None else "")
                if index_ < 0:
                    index_ = widget.findText(text)
                if index_ >= 0:
                    widget.setCurrentIndex(index_)
            else:
                widget.setText("" if value is None else str(value))

    def set_value(self, key: str, value: Any) -> None:
        widget = self.vars.get(key)
        if widget is None:
            return
        if isinstance(widget, QComboBox):
            index_ = widget.findData(value)
            if index_ < 0:
                index_ = widget.findText(str(value))
            if index_ < 0:
                widget.addItem(str(value), value)
                index_ = widget.count() - 1
            widget.setCurrentIndex(index_)
        else:
            widget.setText("" if value is None else str(value))

    def set_state(self, key: str, enabled: bool) -> None:
        widget = self.vars.get(key)
        if widget is not None:
            widget.setEnabled(enabled)
