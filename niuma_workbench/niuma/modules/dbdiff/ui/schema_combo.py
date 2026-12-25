"""Schema 下拉框填充：自动定位并高亮数据源配置对应的模式。"""

from __future__ import annotations

from typing import List

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import QComboBox

from niuma.ui.theme import GOLD


def _find_schema_index(combo: QComboBox, candidate: str) -> int:
    text = (candidate or "").strip()
    if not text:
        return -1
    idx = combo.findText(text, Qt.MatchFlag.MatchFixedString)
    if idx >= 0:
        return idx
    # 达梦/Oracle 返回的模式名通常是大写，这里兜底做大小写不敏感匹配
    target = text.upper()
    for i in range(combo.count()):
        if combo.itemText(i).strip().upper() == target:
            return i
    return -1


def populate_schema_combo(
    combo: QComboBox,
    schemas: List[str],
    preferred: str = "",
    db_name: str = "",
) -> int:
    """填充模式下拉框，并把数据源对应的模式设为当前项并高亮。

    匹配优先级：``preferred``（已有选择/默认模式）> 数据源配置的库名。
    只改显示样式、不改条目文本，业务代码仍可继续用 ``currentText()``
    读取真实模式名。
    """
    combo.clear()
    for schema in schemas:
        combo.addItem(schema, schema)

    target = -1
    for candidate in (preferred, db_name):
        idx = _find_schema_index(combo, candidate)
        if idx >= 0:
            target = idx
            break

    if target >= 0:
        font = QFont(combo.font())
        font.setBold(True)
        combo.setItemData(target, font, Qt.ItemDataRole.FontRole)
        combo.setItemData(target, QColor(GOLD), Qt.ItemDataRole.ForegroundRole)
        combo.setItemData(
            target,
            "数据源配置对应的模式（默认模式/库名）",
            Qt.ItemDataRole.ToolTipRole,
        )
        combo.setCurrentIndex(target)
    return target
