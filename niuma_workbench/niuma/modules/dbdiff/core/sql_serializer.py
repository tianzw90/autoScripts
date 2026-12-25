"""SQL 值安全序列化器、等价性比对与导出文件名生成工具。"""

from __future__ import annotations

import datetime
import re
from decimal import Decimal, InvalidOperation
from typing import Any, List, Optional


# Oracle/达梦 SQL 字符串字面量上限约为 4000 字节（受数据库字符集影响）。
# 取 3000 字节留出余量，超长文本使用 TO_CLOB / CAST(... AS CLOB) 分片拼接。
_ORACLE_TEXT_CHUNK_BYTES = 3000
# Oracle 11g/12c SQL 中 HEXTORAW 的入参为 CHARACTER，保守取 2000 个十六进制字符
# （即 1000 字节原始数据）；超出该上限的 BLOB 改用 PL/SQL 分块写入。
_ORACLE_RAW_CHUNK_BYTES = 1000


class UnsupportedSqlValueError(ValueError):
    """当前方言无法用普通 SQL 字面量安全表达某个值时抛出。"""


def normalize_db_type(db_type: str) -> str:
    """统一数据库类型别名：DM/DM8 -> DAMENG。"""
    normalized = (db_type or "MYSQL").upper().strip()
    if normalized in ("DM", "DM8"):
        return "DAMENG"
    return normalized


def is_large_binary(val: Any, target_db_type: str) -> bool:
    """是否为超过普通 SQL 字面量上限的 Oracle/达梦 BLOB。"""
    if not isinstance(val, (bytes, bytearray, memoryview)):
        return False
    db_type = normalize_db_type(target_db_type)
    return (
        db_type in ("ORACLE", "DAMENG")
        and len(bytes(val)) > _ORACLE_RAW_CHUNK_BYTES
    )


def sanitize_filename_part(text: str, fallback: str = "未命名") -> str:
    """清理文件名中的 Windows 非法字符及空白。"""
    cleaned = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", (text or "").strip())
    cleaned = re.sub(r"\s+", "_", cleaned).strip("._ ")
    return cleaned or fallback


def build_sql_filename(
    prefix: str,
    version_input: str,
    table_comment_or_name: str,
    fallback_table_name: str = "",
    timestamp: Optional[str] = None,
) -> str:
    """按规范生成导出 SQL 文件名：
    `{prefix}_{version_input}.{version_input}_{当前时分秒}__{表中文注释}.sql`
    例如：`V0.0.1_20261130.20261130_143005__用户订单表.sql`

    ``timestamp`` 可传入固定的 HHMMSS（同批导出共用），默认取当前时间。
    """
    clean_prefix = sanitize_filename_part(prefix, "V0.0.1")
    clean_ver = sanitize_filename_part(
        version_input, datetime.datetime.now().strftime("%Y%m%d")
    )
    label = sanitize_filename_part(
        table_comment_or_name,
        sanitize_filename_part(fallback_table_name, "table"),
    )
    time_token = timestamp or datetime.datetime.now().strftime("%H%M%S")
    return f"{clean_prefix}_{clean_ver}.{clean_ver}_{time_token}__{label}.sql"


def _decimal_to_plain_str(val: Decimal) -> str:
    """将 Decimal 转为无科学计数法的十进制字面量。"""
    if val.is_nan() or val.is_infinite():
        return "NULL"
    normalized = val.normalize()
    text = format(normalized, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text if text != "-0" else "0"


def _split_text_by_utf8_bytes(text: str, max_bytes: int) -> List[str]:
    """按 UTF-8 字节上限切分文本，不切断字符。"""
    if not text:
        return [""]
    chunks: List[str] = []
    buf: List[str] = []
    size = 0
    for ch in text:
        ch_size = len(ch.encode("utf-8"))
        if buf and size + ch_size > max_bytes:
            chunks.append("".join(buf))
            buf = []
            size = 0
        buf.append(ch)
        size += ch_size
    if buf:
        chunks.append("".join(buf))
    return chunks


def _quote_text(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def _serialize_mysql_text(text: str) -> str:
    escaped = text.replace("\\", "\\\\").replace("'", "''")
    return f"'{escaped}'"


def _clob_wrap(literal: str, db_type: str) -> str:
    if db_type == "ORACLE":
        return f"TO_CLOB({literal})"
    # 达梦使用标准 CAST，避免依赖 Oracle 兼容函数是否开启
    return f"CAST({literal} AS CLOB)"


def _serialize_oracle_text(text: str, db_type: str) -> str:
    """Oracle/达梦长文本序列化：换行拆分为 CHR(10)/CHR(13)，超长部分转为 CLOB。"""
    normalized = text.replace("\r\n", "\n")
    need_clob = len(normalized.encode("utf-8")) > _ORACLE_TEXT_CHUNK_BYTES

    def _segment_sql(segment: str) -> str:
        chunks = _split_text_by_utf8_bytes(segment, _ORACLE_TEXT_CHUNK_BYTES)
        literals = [
            _clob_wrap(_quote_text(chunk), db_type) if need_clob else _quote_text(chunk)
            for chunk in chunks
        ]
        return " || ".join(literals)

    line_sqls: List[str] = []
    for line in normalized.split("\n"):
        if "\r" in line:
            line_sqls.append(
                " || CHR(13) || ".join(_segment_sql(seg) for seg in line.split("\r"))
            )
        else:
            line_sqls.append(_segment_sql(line))
    return " || CHR(10) || ".join(line_sqls)


def _serialize_binary(val: bytes, db_type: str) -> str:
    """将二进制值序列化为目标方言 SQL 字面量。"""
    if db_type == "MYSQL":
        # MySQL 支持 X'ABCD' 十六进制字面量，长度仅受 max_allowed_packet 限制
        return f"X'{val.hex().upper()}'"

    if not val:
        # Oracle/达梦的 HEXTORAW('') 会得到 NULL，空二进制应使用 EMPTY_BLOB()
        return "EMPTY_BLOB()"

    if len(val) > _ORACLE_RAW_CHUNK_BYTES:
        raise UnsupportedSqlValueError(
            f"BLOB 长度 {len(val)} 字节超过 Oracle/达梦 SQL 字面量安全上限 "
            f"{_ORACLE_RAW_CHUNK_BYTES} 字节，无法在普通 SQL 脚本中导出；"
            "请改用数据库自带的数据泵/导出工具处理该列。"
        )
    return f"HEXTORAW('{val.hex().upper()}')"


def serialize_value(val: Any, target_db_type: str) -> str:
    """将 Python 值安全序列化为目标数据库方言的 SQL 字面量。"""
    db_type = normalize_db_type(target_db_type)

    if val is None:
        return "NULL"

    if isinstance(val, bool):
        return "1" if val else "0"

    if isinstance(val, int):
        return str(val)

    if isinstance(val, Decimal):
        return _decimal_to_plain_str(val)

    if isinstance(val, float):
        try:
            d = Decimal(str(val))
            return _decimal_to_plain_str(d)
        except InvalidOperation:
            return "NULL"

    if isinstance(val, datetime.datetime):
        formatted = val.strftime("%Y-%m-%d %H:%M:%S")
        if db_type == "MYSQL":
            return f"'{formatted}'"
        return f"TO_TIMESTAMP('{formatted}', 'YYYY-MM-DD HH24:MI:SS')"

    if isinstance(val, datetime.date):
        formatted = val.strftime("%Y-%m-%d")
        if db_type == "MYSQL":
            return f"'{formatted}'"
        return f"TO_DATE('{formatted}', 'YYYY-MM-DD')"

    if isinstance(val, (bytes, bytearray, memoryview)):
        return _serialize_binary(bytes(val), db_type)

    text = str(val)
    if db_type == "MYSQL":
        return _serialize_mysql_text(text)
    return _serialize_oracle_text(text, db_type)


def _temporal_day(val: Any) -> Any:
    """把 datetime 的零点值与 date 统一，便于跨库比较。"""
    if isinstance(val, datetime.datetime):
        val = val.replace(microsecond=0)
        if val.time() == datetime.time(0, 0, 0):
            return val.date()
    return val


def _interval_seconds(val: Any) -> Optional[float]:
    if isinstance(val, datetime.timedelta):
        return val.total_seconds()
    if isinstance(val, datetime.time):
        return (
            val.hour * 3600
            + val.minute * 60
            + val.second
            + val.microsecond / 1_000_000
        )
    return None


def values_equal(old_val: Any, new_val: Any) -> bool:
    """比较两个数据库字段值在语义上是否等价。"""
    if old_val is None and new_val is None:
        return True
    if (old_val is None and new_val == "") or (new_val is None and old_val == ""):
        return True
    if old_val is None or new_val is None:
        return False

    if isinstance(old_val, bool):
        old_val = 1 if old_val else 0
    if isinstance(new_val, bool):
        new_val = 1 if new_val else 0

    if isinstance(old_val, (int, float, Decimal)) and isinstance(
        new_val, (int, float, Decimal)
    ):
        try:
            return Decimal(str(old_val)) == Decimal(str(new_val))
        except InvalidOperation:
            return old_val == new_val

    if isinstance(old_val, (datetime.date, datetime.datetime)) and isinstance(
        new_val, (datetime.date, datetime.datetime)
    ):
        return _temporal_day(old_val) == _temporal_day(new_val)

    old_seconds = _interval_seconds(old_val)
    new_seconds = _interval_seconds(new_val)
    if old_seconds is not None and new_seconds is not None:
        return old_seconds == new_seconds

    if isinstance(old_val, (bytes, bytearray, memoryview)) and isinstance(
        new_val, (bytes, bytearray, memoryview)
    ):
        return bytes(old_val) == bytes(new_val)

    return old_val == new_val
