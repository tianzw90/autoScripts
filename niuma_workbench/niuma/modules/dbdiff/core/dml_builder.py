"""生成 INSERT / UPDATE DML，支持 Oracle/达梦大 BLOB 的 PL/SQL 分块写入。

普通 BLOB（<= 1000 字节）仍生成 `HEXTORAW('...')` 普通 SQL；
超过上限的 BLOB 生成匿名块，用 `DBMS_LOB.WRITEAPPEND` 按 1000 字节分块写入。
这样导出的仍然是一个可执行的 .sql 文件，不依赖工作台在运行时直连补数据。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

from niuma.modules.dbdiff.core.models import TableMeta
from niuma.modules.dbdiff.core.sql_serializer import (
    UnsupportedSqlValueError,
    is_large_binary,
    serialize_value,
)


BLOB_CHUNK_BYTES = 1000
# 单个 BLOB 的分块导出上限：避免一个几十 MB 的附件把 .sql 撑到几百 MB。
MAX_CHUNKED_BLOB_BYTES = 10 * 1024 * 1024

# 支持 IGNORE_ROW_ON_DUPKEY_INDEX 提示的数据库类型（Oracle 11g+ / 达梦 DM8）。
_IGNORE_DUPKEY_HINT_DB_TYPES = {"ORACLE", "DAMENG", "DM", "DM8"}
_PLAIN_IDENT_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_$#]*$")


def _hint_ident(raw: str) -> str:
    """提示内的标识符：普通标识符原样输出，其余加双引号。"""
    name = str(raw or "").strip()
    if _PLAIN_IDENT_RE.match(name):
        return name
    return '"' + name.replace('"', '""') + '"'


def build_ignore_dupkey_hint(
    target_db_type: str,
    table_name: str,
    index_columns: Sequence[str],
) -> str:
    """生成 INSERT 的 IGNORE_ROW_ON_DUPKEY_INDEX 提示注释。

    仅当目标库为 Oracle/达梦且提供了可用的唯一索引列时才生成；
    其他数据库（如 MySQL）返回空串，保持普通 INSERT。
    示例：``/*+ IGNORE_ROW_ON_DUPKEY_INDEX(SYS_PERMISSION(ID)) */``
    """
    db_key = (target_db_type or "").upper().strip()
    if db_key not in _IGNORE_DUPKEY_HINT_DB_TYPES:
        return ""
    table = str(table_name or "").strip()
    cols = [str(col).strip() for col in index_columns if str(col or "").strip()]
    if not table or not cols:
        return ""
    col_list = ", ".join(_hint_ident(col) for col in cols)
    return f"/*+ IGNORE_ROW_ON_DUPKEY_INDEX({_hint_ident(table)}({col_list})) */"


def resolve_unique_key_columns(
    meta: Optional[TableMeta],
    key_cols: Sequence[str],
) -> List[str]:
    """返回与 ``key_cols`` 匹配的物理主键/唯一索引原始列名；无匹配返回空列表。

    提示要求列组合能对应表上真实存在的唯一索引（主键索引也算），
    用户临时指定的联合键若没有物理唯一索引支撑则不能用于该提示。
    """
    if meta is None:
        return []
    wanted = [str(c).upper() for c in key_cols if str(c or "").strip()]
    if not wanted:
        return []

    def _raw_names(index_cols: Sequence[str]) -> List[str]:
        raw: List[str] = []
        for norm in index_cols:
            col_meta = meta.columns.get(str(norm).upper())
            if col_meta is None:
                return []
            raw.append(col_meta.raw_name)
        return raw

    def _same_columns(index_cols: Sequence[str]) -> bool:
        normalized = [str(c).upper() for c in index_cols]
        return len(normalized) == len(wanted) and set(normalized) == set(wanted)

    if meta.primary_keys and _same_columns(meta.primary_keys):
        raw = _raw_names(meta.primary_keys)
        if raw:
            return raw
    for idx in meta.indexes:
        if idx.is_unique and _same_columns(idx.columns):
            raw = _raw_names(idx.columns)
            if raw:
                return raw
    return []


def resolve_insert_dupkey_hint(
    target_db_type: str,
    table_name: str,
    key_cols: Sequence[str],
    metas: Sequence[Optional[TableMeta]],
) -> str:
    """判断是否需要给 INSERT 加忽略重复键提示，并生成提示文本。

    依次在给定的表元数据中查找与 ``key_cols`` 匹配的唯一索引：
    找到则返回完整提示；数据库不支持或没有对应唯一索引时返回空串。
    """
    db_key = (target_db_type or "").upper().strip()
    if db_key not in _IGNORE_DUPKEY_HINT_DB_TYPES:
        return ""
    for meta in metas:
        index_cols = resolve_unique_key_columns(meta, key_cols)
        if index_cols:
            return build_ignore_dupkey_hint(target_db_type, table_name, index_cols)
    return ""


def _oversized_blob_error(norm: str, value: Any) -> Optional[str]:
    size = len(_as_bytes(value))
    if size <= MAX_CHUNKED_BLOB_BYTES:
        return None
    return (
        f"列 {norm}: BLOB 长度 {size} 字节超过分块导出上限 "
        f"{MAX_CHUNKED_BLOB_BYTES} 字节；建议改用数据库自带 dexp/dimp 导出该表"
    )


@dataclass(frozen=True)
class DmlStatement:
    """一条生成的 DML（可能是普通语句，也可能是 PL/SQL 匿名块）。"""

    sql: Optional[str] = None
    error: Optional[str] = None
    chunked: bool = False


def _append_chunks_sql(var_name: str, value: bytes) -> List[str]:
    """生成把 bytes 分块追加到 BLOB 变量的 PL/SQL 语句。"""
    lines: List[str] = []
    for offset in range(0, len(value), BLOB_CHUNK_BYTES):
        chunk = value[offset : offset + BLOB_CHUNK_BYTES]
        lines.append(
            f"  DBMS_LOB.WRITEAPPEND({var_name}, {len(chunk)}, "
            f"HEXTORAW('{chunk.hex().upper()}'));"
        )
    return lines


def _as_bytes(value: Any) -> bytes:
    return bytes(value)


def build_insert_statement(
    target_qual: str,
    columns: Sequence[Tuple[str, str]],
    row: Dict[str, Any],
    target_db_type: str,
    ignore_dupkey_hint: str = "",
) -> DmlStatement:
    """生成 INSERT。

    ``columns`` 为 (标准化列名, 已转义的列名) 序列。
    ``ignore_dupkey_hint`` 为 ``resolve_insert_dupkey_hint`` 生成的提示
    （如 ``/*+ IGNORE_ROW_ON_DUPKEY_INDEX(T(ID)) */``），仅用于普通 INSERT；
    大 BLOB 列走 ``INSERT ... RETURNING ... INTO`` 分块写入，跳过忽略重复键
    提示，避免跳过行时 RETURNING INTO 因无数据而报错。
    """
    large_norms = {
        norm
        for norm, _quoted in columns
        if is_large_binary(row.get(norm), target_db_type)
    }
    for norm in large_norms:
        error = _oversized_blob_error(norm, row.get(norm))
        if error is not None:
            return DmlStatement(error=error)
    values: List[str] = []
    for norm, _quoted in columns:
        if norm in large_norms:
            values.append("EMPTY_BLOB()")
            continue
        try:
            values.append(serialize_value(row.get(norm), target_db_type))
        except UnsupportedSqlValueError as exc:
            return DmlStatement(error=f"列 {norm}: {exc}")

    col_list = ", ".join(quoted for _norm, quoted in columns)
    value_list = ", ".join(values)
    hint = (ignore_dupkey_hint or "").strip()
    if not large_norms:
        insert_head = f"INSERT {hint} INTO" if hint else "INSERT INTO"
        return DmlStatement(
            sql=f"{insert_head} {target_qual} ({col_list}) VALUES ({value_list});"
        )

    large_columns = [
        (norm, quoted) for norm, quoted in columns if norm in large_norms
    ]
    variables = [f"v_blob_{index}" for index in range(1, len(large_columns) + 1)]
    lines = ["DECLARE"]
    lines.extend(f"  {name} BLOB;" for name in variables)
    lines.append("BEGIN")
    returning_cols = ", ".join(quoted for _norm, quoted in large_columns)
    returning_vars = ", ".join(variables)
    lines.append(
        f"  INSERT INTO {target_qual} ({col_list}) VALUES ({value_list}) "
        f"RETURNING {returning_cols} INTO {returning_vars};"
    )
    for (norm, _quoted), variable in zip(large_columns, variables):
        lines.extend(_append_chunks_sql(variable, _as_bytes(row.get(norm))))
    lines.extend(["END;", "/"])
    return DmlStatement(sql="\n".join(lines), chunked=True)


def build_update_statement(
    target_qual: str,
    set_columns: Sequence[Tuple[str, str, Any]],
    where_sql: str,
    target_db_type: str,
) -> DmlStatement:
    """生成 UPDATE。

    ``set_columns`` 为 (标准化列名, 已转义列名, 新值) 序列。
    大 BLOB 列先 UPDATE 为 EMPTY_BLOB()，再 SELECT ... FOR UPDATE
    取得 locator，最后分块追加。其余列照常 SET。
    """
    if not where_sql.strip():
        return DmlStatement(error="缺少主键条件，无法分块写入 BLOB")
    if not set_columns:
        return DmlStatement()

    large_norms = {
        norm
        for norm, _quoted, value in set_columns
        if is_large_binary(value, target_db_type)
    }
    for norm, _quoted, value in set_columns:
        if norm not in large_norms:
            continue
        error = _oversized_blob_error(norm, value)
        if error is not None:
            return DmlStatement(error=error)
    set_parts: List[str] = []
    for norm, quoted, value in set_columns:
        if norm in large_norms:
            set_parts.append(f"{quoted} = EMPTY_BLOB()")
            continue
        try:
            set_parts.append(f"{quoted} = {serialize_value(value, target_db_type)}")
        except UnsupportedSqlValueError as exc:
            return DmlStatement(error=f"列 {norm}: {exc}")

    plain = (
        f"UPDATE {target_qual} SET {', '.join(set_parts)} WHERE {where_sql};"
    )
    if not large_norms:
        return DmlStatement(sql=plain)

    large_columns = [
        (norm, quoted) for norm, quoted, _value in set_columns if norm in large_norms
    ]
    variables = [f"v_blob_{index}" for index in range(1, len(large_columns) + 1)]
    lines = ["DECLARE"]
    lines.extend(f"  {name} BLOB;" for name in variables)
    lines.append("BEGIN")
    lines.append(
        f"  UPDATE {target_qual} SET {', '.join(set_parts)} WHERE {where_sql};"
    )
    select_cols = ", ".join(quoted for _norm, quoted in large_columns)
    select_vars = ", ".join(variables)
    lines.append(
        f"  SELECT {select_cols} INTO {select_vars} FROM {target_qual} "
        f"WHERE {where_sql} FOR UPDATE;"
    )
    values_by_norm = {norm: value for norm, _quoted, value in set_columns}
    for (norm, _quoted), variable in zip(large_columns, variables):
        lines.extend(_append_chunks_sql(variable, _as_bytes(values_by_norm[norm])))
    lines.extend(["END;", "/"])
    return DmlStatement(sql="\n".join(lines), chunked=True)
