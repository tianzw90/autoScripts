"""跨方言值规范化：主键 Key 归一化与行签名（Row Signature）计算。

数据库端 Hash 在不同方言之间不可比（日期/数字格式、NULL 表示、CHAR 补空格等均不同），
因此跨库或包含 LOB 的表改用 Python 侧规范化签名。规范化规则与
``sql_serializer.values_equal`` 保持一致，保证“签名相同 => 值等价”。
"""

from __future__ import annotations

import datetime
import hashlib
from decimal import Decimal, InvalidOperation
from typing import Any, List, Optional, Sequence

from niuma.modules.dbdiff.core.models import ColumnMeta


_CHAR_TYPES = {"CHAR", "NCHAR", "CHARACTER"}


def _decimal_text(val: Decimal) -> str:
    """将 Decimal 转为无科学计数法、去尾零的文本。"""
    if val.is_nan() or val.is_infinite():
        return "NULL"
    normalized = val.normalize()
    text = format(normalized, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


def _is_char_column(col: Optional[ColumnMeta]) -> bool:
    if col is None:
        return False
    return (col.raw_type or "").strip().upper() in _CHAR_TYPES


def _maybe_strip_char_padding(val: str, col: Optional[ColumnMeta]) -> str:
    """Oracle/达梦 CHAR 会补齐尾随空格，MySQL 默认不返回，统一去除以便跨库比较。"""
    return val.rstrip(" ") if _is_char_column(col) else val


def normalize_key_value(val: Any, col: Optional[ColumnMeta] = None) -> Any:
    """把主键值归一化为可哈希、跨方言可比较的 Key。

    注意：空字符串不转换为 None，避免 MySQL 中合法的空字符串主键在回查时
    被错误地绑定为 IS NULL。
    """
    if val is None:
        return None
    if isinstance(val, bool):
        return int(val)
    if isinstance(val, Decimal):
        if val.is_nan() or val.is_infinite():
            return str(val)
        if val == val.to_integral_value():
            return int(val)
        return val
    if isinstance(val, datetime.datetime):
        val = val.replace(microsecond=0)
        # Oracle DATE 常以 00:00:00 的 datetime 返回，与 Python date 统一
        if val.time() == datetime.time(0, 0, 0):
            return val.date()
        return val
    if isinstance(val, datetime.date):
        return val
    if isinstance(val, (bytearray, memoryview)):
        return bytes(val)
    if isinstance(val, str):
        return _maybe_strip_char_padding(val, col)
    return val


def _canonical_part(val: Any, col: Optional[ColumnMeta]) -> str:
    """单个字段值的规范化文本（带类型标签，长度前缀由调用方添加）。"""
    # None 与空字符串在 Oracle 中语义相同，统一视为空
    if val is None or (isinstance(val, str) and val == ""):
        return "N"

    if isinstance(val, bool):
        return "N" + ("1" if val else "0")

    if isinstance(val, int):
        return "N" + str(val)

    if isinstance(val, Decimal):
        if val.is_nan() or val.is_infinite():
            return "S" + str(val)
        return "N" + _decimal_text(val)

    if isinstance(val, float):
        try:
            return "N" + _decimal_text(Decimal(str(val)))
        except (InvalidOperation, ValueError):
            return "S" + str(val)

    if isinstance(val, datetime.datetime):
        val = val.replace(microsecond=0)
        if val.time() == datetime.time(0, 0, 0):
            return "T" + val.date().isoformat()
        return "T" + val.strftime("%Y-%m-%d %H:%M:%S")

    if isinstance(val, datetime.date):
        return "T" + val.isoformat()

    if isinstance(val, datetime.time):
        seconds = (
            val.hour * 3600 + val.minute * 60 + val.second + val.microsecond / 1_000_000
        )
        return "U" + _decimal_text(Decimal(str(seconds)))

    if isinstance(val, datetime.timedelta):
        return "U" + _decimal_text(Decimal(str(val.total_seconds())))

    if isinstance(val, (bytes, bytearray, memoryview)):
        data = bytes(val)
        return "X" + hashlib.sha256(data).hexdigest()

    if isinstance(val, str):
        return "S" + _maybe_strip_char_padding(val, col)

    return "S" + str(val)


def build_row_signature(
    values: Sequence[Any],
    col_metas: Sequence[Optional[ColumnMeta]],
) -> str:
    """根据一行中参与对比的值生成 SHA-256 签名（大写十六进制）。

    每个规范化片段前附加 8 字节长度前缀，避免分隔符出现在值中造成拼接歧义。
    """
    digest = hashlib.sha256()
    for val, col in zip(values, col_metas):
        part = _canonical_part(val, col).encode("utf-8", "surrogatepass")
        digest.update(len(part).to_bytes(8, "big"))
        digest.update(part)
    return digest.hexdigest().upper()


def row_signature(row: dict, col_names: List[str], table_columns: dict) -> str:
    """从 ``{norm_name: value}`` 行字典生成签名。"""
    values = [row.get(name) for name in col_names]
    metas = [table_columns.get(name) for name in col_names]
    return build_row_signature(values, metas)
