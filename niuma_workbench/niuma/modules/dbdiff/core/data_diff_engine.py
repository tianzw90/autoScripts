"""核心算法引擎：基于行签名的增量数据对比（Insert / Update / Delete）。

同类型数据库且不含 LOB 时优先使用数据库端 Row-Hash 以减少网络传输；
跨方言或包含 BLOB/CLOB 的表改用 Python 侧规范化签名，避免不同数据库
哈希实现/格式化差异导致漏检或全表误判。
"""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional, Tuple

from niuma.modules.dbdiff.core.db_client import DBClient
from niuma.modules.dbdiff.core.dml_builder import (
    build_insert_statement,
    build_update_statement,
    resolve_insert_dupkey_hint,
)
from niuma.modules.dbdiff.core.models import DataDiffResult, MissingPrimaryKeyException, TableMeta
from niuma.modules.dbdiff.core.sql_serializer import serialize_value, values_equal
from niuma.modules.dbdiff.core.value_utils import build_row_signature, normalize_key_value


LogCallback = Optional[Callable[[str], None]]

_LOB_TYPES = {"BLOB", "CLOB"}


def _chunked(items: List[Any], size: int) -> List[List[Any]]:
    return [items[i : i + size] for i in range(0, len(items), size)]


def _build_where_clause(
    dialect: Any,
    pk_cols: List[str],
    pk_raw_map: Dict[str, str],
    pk_tuple: Tuple[Any, ...],
    target_db_type: str,
) -> str:
    parts = []
    for pk_norm, val in zip(pk_cols, pk_tuple):
        col_q = dialect.quote_ident(pk_raw_map.get(pk_norm, pk_norm))
        if val is None:
            parts.append(f"{col_q} IS NULL")
        else:
            parts.append(f"{col_q} = {serialize_value(val, target_db_type)}")
    return " AND ".join(parts)


def _has_lob(meta: TableMeta) -> bool:
    return any(col.norm_type in _LOB_TYPES for col in meta.columns.values())


def _collect_server_hashes(
    client: DBClient,
    schema: str,
    meta: TableMeta,
    pk_cols: List[str],
    hash_cols: List[str],
    batch_size: int,
) -> Dict[Tuple[Any, ...], str]:
    hashes: Dict[Tuple[Any, ...], str] = {}
    for pk_tuple, row_hash in client.iter_row_hashes(
        schema, meta, pk_cols, hash_col_names=hash_cols, batch_size=batch_size
    ):
        hashes[pk_tuple] = row_hash
    return hashes


def _collect_python_hashes(
    client: DBClient,
    schema: str,
    meta: TableMeta,
    pk_cols: List[str],
    hash_cols: List[str],
) -> Dict[Tuple[Any, ...], str]:
    pk_metas = [meta.columns[k] for k in pk_cols]
    hash_metas = [meta.columns[k] for k in hash_cols]
    hashes: Dict[Tuple[Any, ...], str] = {}
    for row in client.iter_all_rows(schema, meta, col_names=hash_cols):
        pk_tuple = tuple(
            normalize_key_value(row.get(name), col_meta)
            for name, col_meta in zip(pk_cols, pk_metas)
        )
        hashes[pk_tuple] = build_row_signature(
            [row.get(name) for name in hash_cols], hash_metas
        )
    return hashes


def diff_table_data(
    old_client: DBClient,
    old_schema: str,
    old_meta: TableMeta,
    new_client: DBClient,
    new_schema: str,
    new_meta: TableMeta,
    target_table_name: Optional[str] = None,
    custom_pks: Optional[List[str]] = None,
    hash_batch_size: int = 5000,
    fetch_batch_size: int = 500,
    log_cb: LogCallback = None,
    include_schema: bool = True,
) -> DataDiffResult:
    """对比 Old 表与 New 表的数据差异，生成目标库方言的增量 DML 语句。

    ``include_schema=False`` 时 DML 中的表名不写模式前缀（如
    ``INSERT INTO "T_ORDER" ...``），便于在目标库默认模式/当前连接下执行。
    """
    display_table = target_table_name or new_meta.table_name
    pk_cols = (
        [c.upper() for c in custom_pks]
        if custom_pks
        else list(new_meta.primary_keys or old_meta.primary_keys)
    )

    if not pk_cols:
        all_raw_cols = [c.raw_name for c in new_meta.columns.values()]
        raise MissingPrimaryKeyException(display_table, all_raw_cols)

    for pk in pk_cols:
        if pk not in old_meta.columns or pk not in new_meta.columns:
            raise ValueError(
                f"表 {display_table} 的主键列 {pk} 在对比双侧中不完全存在，无法执行行级比对。"
            )

    common_cols = [
        norm_name for norm_name in new_meta.columns.keys() if norm_name in old_meta.columns
    ]

    # ------------------------------------------------------------------
    # 1. 采集双侧行签名
    # ------------------------------------------------------------------
    use_server_hash = (
        old_client.db_type == new_client.db_type
        and not _has_lob(old_meta)
        and not _has_lob(new_meta)
        and getattr(old_client, "server_hash_ok", None) is not False
        and getattr(new_client, "server_hash_ok", None) is not False
    )
    old_hashes: Dict[Tuple[Any, ...], str] = {}
    new_hashes: Dict[Tuple[Any, ...], str] = {}

    if use_server_hash:
        if log_cb:
            log_cb(f"正在计算表 {display_table} 的数据库端 Row-Hash ...")
        try:
            old_hashes = _collect_server_hashes(
                old_client, old_schema, old_meta, pk_cols, common_cols, hash_batch_size
            )
            new_hashes = _collect_server_hashes(
                new_client, new_schema, new_meta, pk_cols, common_cols, hash_batch_size
            )
            old_client.server_hash_ok = True
            new_client.server_hash_ok = True
        except Exception as exc:  # noqa: BLE001 - 数据库端哈希不可用时回退 Python 实现
            if log_cb:
                log_cb(
                    f"  数据库端 Row-Hash 不可用（{exc}），"
                    "改用 Python 规范化签名继续对比。"
                )
            old_client.server_hash_ok = False
            new_client.server_hash_ok = False
            use_server_hash = False
            old_hashes = {}
            new_hashes = {}

    if not use_server_hash:
        if log_cb:
            log_cb(f"正在按 Python 规范化签名计算表 {display_table} 的差异 ...")
        old_hashes = _collect_python_hashes(
            old_client, old_schema, old_meta, pk_cols, common_cols
        )
        new_hashes = _collect_python_hashes(
            new_client, new_schema, new_meta, pk_cols, common_cols
        )

    old_keys = set(old_hashes.keys())
    new_keys = set(new_hashes.keys())

    insert_pks = sorted(new_keys - old_keys, key=lambda x: tuple(str(v) for v in x))
    delete_pks = sorted(old_keys - new_keys, key=lambda x: tuple(str(v) for v in x))
    update_pks = sorted(
        [pk for pk in (new_keys & old_keys) if new_hashes[pk] != old_hashes[pk]],
        key=lambda x: tuple(str(v) for v in x),
    )

    result = DataDiffResult(
        table_name=display_table,
        table_comment=(new_meta.comment or old_meta.comment or "").strip(),
        old_row_count=len(old_hashes),
        new_row_count=len(new_hashes),
        used_pks=pk_cols,
    )

    target_dialect = old_client.dialect
    target_db_type = old_client.db_type
    sql_schema = old_schema if include_schema else ""
    target_qual = target_dialect.qualify_table(sql_schema, display_table)

    target_col_raw_map: Dict[str, str] = {
        k: (old_meta.columns[k].raw_name if k in old_meta.columns else new_meta.columns[k].raw_name)
        for k in new_meta.columns.keys()
    }

    # ------------------------------------------------------------------
    # 2. INSERT
    # ------------------------------------------------------------------
    insert_cols = [k for k in new_meta.columns.keys() if k in old_meta.columns]
    if not insert_cols:
        insert_cols = list(new_meta.columns.keys())
    insert_columns = [
        (k, target_dialect.quote_ident(target_col_raw_map[k])) for k in insert_cols
    ]
    # Oracle/达梦下按表上真实存在的唯一索引（主键索引或唯一索引）生成
    # IGNORE_ROW_ON_DUPKEY_INDEX 提示；无匹配索引或 MySQL 时不加。
    insert_dupkey_hint = resolve_insert_dupkey_hint(
        target_db_type, display_table, pk_cols, (new_meta, old_meta)
    )
    for batch in _chunked(insert_pks, fetch_batch_size):
        rows = new_client.fetch_rows_by_pks(
            new_schema, new_meta, pk_cols, batch, select_cols=insert_cols
        )
        for pk_tuple in batch:
            row = rows.get(pk_tuple)
            if not row:
                continue
            built = build_insert_statement(
                target_qual,
                insert_columns,
                row,
                target_db_type,
                ignore_dupkey_hint=insert_dupkey_hint,
            )
            if built.error is not None:
                result.skipped_count += 1
                result.warnings.append(f"跳过 INSERT（主键 {pk_tuple}）：{built.error}")
                continue
            if built.sql:
                result.insert_sqls.append(built.sql)
            if built.chunked:
                result.chunked_count += 1
    result.insert_count = len(result.insert_sqls)

    # ------------------------------------------------------------------
    # 3. UPDATE
    # ------------------------------------------------------------------
    non_pk_common_cols = [c for c in common_cols if c not in pk_cols]
    for batch in _chunked(update_pks, fetch_batch_size):
        old_rows = old_client.fetch_rows_by_pks(
            old_schema, old_meta, pk_cols, batch, select_cols=common_cols
        )
        new_rows = new_client.fetch_rows_by_pks(
            new_schema, new_meta, pk_cols, batch, select_cols=common_cols
        )
        for pk_tuple in batch:
            o_row = old_rows.get(pk_tuple)
            n_row = new_rows.get(pk_tuple)
            if not o_row or not n_row:
                continue
            changed_columns: List[Tuple[str, str, Any]] = []
            for col_norm in non_pk_common_cols:
                o_val = o_row.get(col_norm)
                n_val = n_row.get(col_norm)
                if not values_equal(o_val, n_val):
                    changed_columns.append(
                        (
                            col_norm,
                            target_dialect.quote_ident(target_col_raw_map[col_norm]),
                            n_val,
                        )
                    )
            if not changed_columns:
                continue
            where_sql = _build_where_clause(
                target_dialect, pk_cols, target_col_raw_map, pk_tuple, target_db_type
            )
            built = build_update_statement(
                target_qual, changed_columns, where_sql, target_db_type
            )
            if built.error is not None:
                result.skipped_count += 1
                result.warnings.append(
                    f"跳过 UPDATE（主键 {pk_tuple}）：{built.error}"
                )
                continue
            if built.sql:
                result.update_sqls.append(built.sql)
            if built.chunked:
                result.chunked_count += 1
    result.update_count = len(result.update_sqls)

    # ------------------------------------------------------------------
    # 4. DELETE
    # ------------------------------------------------------------------
    for pk_tuple in delete_pks:
        where_sql = _build_where_clause(
            target_dialect, pk_cols, target_col_raw_map, pk_tuple, target_db_type
        )
        result.delete_sqls.append(f"DELETE FROM {target_qual} WHERE {where_sql};")
    result.delete_count = len(result.delete_sqls)

    if log_cb:
        chunked = (
            f", {result.chunked_count} 行大 BLOB 分块导出"
            if result.chunked_count
            else ""
        )
        skipped = (
            f", {result.skipped_count} 行因值无法序列化跳过"
            if result.skipped_count
            else ""
        )
        log_cb(
            f"  表 {display_table} 比对完成：+{result.insert_count} 新增, "
            f"~{result.update_count} 修改, -{result.delete_count} 删除"
            f"{chunked}{skipped}"
        )
    return result
