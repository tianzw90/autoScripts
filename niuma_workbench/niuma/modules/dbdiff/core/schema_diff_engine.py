"""模块二引擎：跨库表结构与字段/主键/索引对比（生成 DDL + DML 联合脚本）。"""

from __future__ import annotations

from typing import Callable, Dict, List, Optional, Tuple

from niuma.modules.dbdiff.core.data_diff_engine import diff_table_data
from niuma.modules.dbdiff.core.db_client import DBClient
from niuma.modules.dbdiff.core.dml_builder import (
    build_insert_statement,
    resolve_insert_dupkey_hint,
)
from niuma.modules.dbdiff.core.models import (
    ColumnMeta,
    DataDiffResult,
    MissingPrimaryKeyException,
    SchemaDiffResult,
    TableMeta,
    TableSchemaDiff,
)


LogCallback = Optional[Callable[[str], None]]


def _column_diff_reasons(
    src_col: ColumnMeta,
    tgt_col: ColumnMeta,
    target_dialect_type: str,
) -> Tuple[bool, List[str]]:
    """对比同名字段属性，返回 (是否需要修改, 差异描述列表)。"""
    reasons: List[str] = []

    if src_col.norm_type != tgt_col.norm_type:
        reasons.append(f"类型变更 {tgt_col.raw_type}({tgt_col.norm_type}) -> {src_col.raw_type}({src_col.norm_type})")
    else:
        if src_col.norm_type == "STRING" and src_col.length != tgt_col.length:
            reasons.append(f"长度变更 {tgt_col.length} -> {src_col.length}")
        if src_col.norm_type == "DECIMAL":
            if (src_col.precision != tgt_col.precision) or (src_col.scale != tgt_col.scale):
                reasons.append(
                    f"精度变更 ({tgt_col.precision},{tgt_col.scale}) -> ({src_col.precision},{src_col.scale})"
                )

    if src_col.nullable != tgt_col.nullable:
        old_n = "NULL" if tgt_col.nullable else "NOT NULL"
        new_n = "NULL" if src_col.nullable else "NOT NULL"
        reasons.append(f"空值约束 {old_n} -> {new_n}")

    src_def = (src_col.default_val or "").strip()
    tgt_def = (tgt_col.default_val or "").strip()
    if src_def != tgt_def:
        reasons.append(f"默认值 {tgt_def or '无'} -> {src_def or '无'}")

    return bool(reasons), reasons


class SchemaDiffEngine:
    """跨库结构与数据联合对比引擎。"""

    def compare_schemas(
        self,
        source_client: DBClient,
        source_schema: str,
        target_client: DBClient,
        target_schema: str,
        compare_ddl: bool = True,
        compare_dml: bool = True,
        custom_pk_map: Optional[Dict[str, List[str]]] = None,
        log_cb: LogCallback = None,
        include_schema: bool = True,
    ) -> SchemaDiffResult:
        """对比 Source Schema（基准）与 Target Schema（待同步）。

        ``include_schema=False`` 时生成的 DDL/DML 均不带模式前缀，
        适用于预览/导出后在目标库默认模式下执行。
        """
        custom_pk_map = custom_pk_map or {}
        if log_cb:
            log_cb(f"正在获取源库 {source_schema} 与目标库 {target_schema} 表清单...")

        src_raw_list = source_client.list_tables(source_schema)
        tgt_raw_list = target_client.list_tables(target_schema)
        src_tables = {name.upper(): name for name, _ in src_raw_list}
        tgt_tables = {name.upper(): name for name, _ in tgt_raw_list}
        src_comments = {name.upper(): (cmt or "").strip() for name, cmt in src_raw_list}
        tgt_comments = {name.upper(): (cmt or "").strip() for name, cmt in tgt_raw_list}

        all_table_keys = sorted(set(src_tables.keys()) | set(tgt_tables.keys()))
        result = SchemaDiffResult(
            source_schema=source_schema,
            target_schema=target_schema,
        )
        tgt_dialect = target_client.dialect
        sql_schema = target_schema if include_schema else ""

        for idx, t_key in enumerate(all_table_keys, start=1):
            # 1. 仅源库存在（需在目标库建表，若勾选 DML 则同步导出初始 INSERT 数据）
            if t_key in src_tables and t_key not in tgt_tables:
                src_name = src_tables[t_key]
                td = TableSchemaDiff(
                    table_name=src_name,
                    diff_category="ONLY_SOURCE",
                    table_comment=src_comments.get(t_key, ""),
                )
                if compare_ddl or compare_dml:
                    if log_cb:
                        log_cb(f"[{idx}/{len(all_table_keys)}] 读取新表 {src_name} ...")
                    src_meta = source_client.get_table_meta(source_schema, src_name)
                    if src_meta.comment:
                        td.table_comment = src_meta.comment.strip()
                    if compare_ddl:
                        td.create_sqls.extend(
                            tgt_dialect.build_create_table_sql(sql_schema, src_meta)
                        )
                        td.detail_messages.append(
                            f"目标库缺失该表，将生成 CREATE TABLE（含 {len(src_meta.columns)} 个字段）"
                        )
                    if compare_dml and src_meta.columns:
                        col_keys = list(src_meta.columns.keys())
                        columns = [
                            (
                                k,
                                tgt_dialect.quote_ident(
                                    src_meta.columns[k].raw_name
                                ),
                            )
                            for k in col_keys
                        ]
                        target_qual = tgt_dialect.qualify_table(sql_schema, src_name)
                        insert_sqls: List[str] = []
                        warnings: List[str] = []
                        skipped = 0
                        chunked = 0
                        total_rows = 0
                        dupkey_key_cols = list(src_meta.primary_keys)
                        if not dupkey_key_cols:
                            dupkey_key_cols = next(
                                (idx.columns for idx in src_meta.indexes if idx.is_unique),
                                [],
                            )
                        insert_dupkey_hint = resolve_insert_dupkey_hint(
                            target_client.db_type,
                            src_name,
                            dupkey_key_cols,
                            (src_meta,),
                        )
                        for row_dict in source_client.iter_all_rows(source_schema, src_meta):
                            total_rows += 1
                            built = build_insert_statement(
                                target_qual,
                                columns,
                                row_dict,
                                target_client.db_type,
                                ignore_dupkey_hint=insert_dupkey_hint,
                            )
                            if built.error is not None:
                                skipped += 1
                                warnings.append(f"跳过初始数据行：{built.error}")
                                continue
                            if built.sql:
                                insert_sqls.append(built.sql)
                            if built.chunked:
                                chunked += 1
                        if insert_sqls or skipped:
                            td.data_diff = DataDiffResult(
                                table_name=src_name,
                                table_comment=td.table_comment,
                                old_row_count=0,
                                new_row_count=total_rows,
                                insert_count=len(insert_sqls),
                                skipped_count=skipped,
                                chunked_count=chunked,
                                insert_sqls=insert_sqls,
                                warnings=warnings,
                            )
                            summary = f"新表初始数据: +{len(insert_sqls)} 条 INSERT"
                            if chunked:
                                summary += f"，{chunked} 行大 BLOB 分块导出"
                            if skipped:
                                summary += f"，{skipped} 行未生成 SQL"
                            td.detail_messages.append(summary)
                            td.detail_messages.extend(
                                f"警告: {warning}" for warning in warnings
                            )
                result.table_diffs.append(td)
                continue

            # 2. 仅目标库存在（多余表，默认注释态 DROP TABLE）
            if t_key in tgt_tables and t_key not in src_tables:
                tgt_name = tgt_tables[t_key]
                td = TableSchemaDiff(
                    table_name=tgt_name,
                    diff_category="ONLY_TARGET",
                    table_comment=tgt_comments.get(t_key, ""),
                )
                if compare_ddl:
                    td.drop_sqls.append(
                        tgt_dialect.build_drop_table_sql(sql_schema, tgt_name)
                    )
                    td.detail_messages.append("源库不存在该表，生成高危 DROP TABLE（默认注释）")
                result.table_diffs.append(td)
                continue

            # 3. 双侧均存在：对比结构与数据
            src_name = src_tables[t_key]
            tgt_name = tgt_tables[t_key]
            if log_cb:
                log_cb(f"[{idx}/{len(all_table_keys)}] 正在对比表 {tgt_name} ...")

            src_meta = source_client.get_table_meta(source_schema, src_name)
            tgt_meta = target_client.get_table_meta(target_schema, tgt_name)
            tbl_comment = (
                (src_meta.comment or "").strip()
                or (tgt_meta.comment or "").strip()
                or src_comments.get(t_key, "")
                or tgt_comments.get(t_key, "")
            )
            td = TableSchemaDiff(
                table_name=tgt_name,
                diff_category="SAME",
                table_comment=tbl_comment,
            )

            if compare_ddl:
                self._diff_table_structure(
                    src_meta, tgt_meta, sql_schema, tgt_dialect, td
                )

            if compare_dml:
                try:
                    custom_pks = custom_pk_map.get(t_key) or custom_pk_map.get(tgt_name)
                    data_diff = diff_table_data(
                        old_client=target_client,
                        old_schema=target_schema,
                        old_meta=tgt_meta,
                        new_client=source_client,
                        new_schema=source_schema,
                        new_meta=src_meta,
                        target_table_name=tgt_name,
                        custom_pks=custom_pks,
                        log_cb=log_cb,
                        include_schema=include_schema,
                    )
                    td.data_diff = data_diff
                    td.detail_messages.extend(
                        f"警告: {warning}" for warning in data_diff.warnings
                    )
                    if data_diff.has_changes:
                        summary = (
                            f"数据差异: +{data_diff.insert_count} 新增 / "
                            f"~{data_diff.update_count} 修改 / -{data_diff.delete_count} 删除"
                        )
                        if data_diff.chunked_count:
                            summary += (
                                f" / {data_diff.chunked_count} 行大 BLOB 分块导出"
                            )
                        if data_diff.skipped_count:
                            summary += f" / {data_diff.skipped_count} 行未生成 SQL"
                        td.detail_messages.append(summary)
                except MissingPrimaryKeyException:
                    raise
                except Exception as exc:
                    td.detail_messages.append(f"数据对比异常: {exc}")

            if td.has_ddl_changes or td.has_dml_changes:
                td.diff_category = "MODIFIED"
            result.table_diffs.append(td)

        return result

    @staticmethod
    def _diff_table_structure(
        src_meta: TableMeta,
        tgt_meta: TableMeta,
        sql_schema: str,
        tgt_dialect: object,
        td: TableSchemaDiff,
    ) -> None:
        is_oracle_dm = getattr(tgt_dialect, "db_type", "") in ("ORACLE", "DAMENG")

        # 0. 表注释对比（去除首尾空白，None 视为空串）
        src_comment = (src_meta.comment or "").strip()
        tgt_comment = (tgt_meta.comment or "").strip()
        if src_comment != tgt_comment:
            td.alter_sqls.append(
                tgt_dialect.build_table_comment_sql(
                    sql_schema, tgt_meta.table_name, src_meta.comment or ""
                )
            )
            td.detail_messages.append(
                f"表注释变更: {tgt_comment or '无'} -> {src_comment or '无'}"
            )

        # 1. 字段对比
        for col_key, src_col in src_meta.columns.items():
            if col_key not in tgt_meta.columns:
                td.alter_sqls.extend(
                    tgt_dialect.build_add_column_sql(
                        sql_schema, tgt_meta.table_name, src_col
                    )
                )
                td.detail_messages.append(f"新增字段: {src_col.raw_name} ({src_col.raw_type})")
            else:
                tgt_col = tgt_meta.columns[col_key]
                changed, reasons = _column_diff_reasons(
                    src_col, tgt_col, tgt_dialect.db_type
                )
                src_col_comment = (src_col.comment or "").strip()
                tgt_col_comment = (tgt_col.comment or "").strip()
                comment_changed = src_col_comment != tgt_col_comment
                if changed:
                    include_nullability = src_col.nullable != tgt_col.nullable
                    td.alter_sqls.extend(
                        tgt_dialect.build_modify_column_sql(
                            sql_schema,
                            tgt_meta.table_name,
                            tgt_col,
                            src_col,
                            include_nullability=include_nullability,
                        )
                    )
                    td.detail_messages.append(
                        f"字段变更 [{tgt_col.raw_name}]: {'; '.join(reasons)}"
                    )
                    if comment_changed and is_oracle_dm:
                        # MySQL 的 MODIFY COLUMN 已携带源列注释，无需重复生成
                        td.alter_sqls.append(
                            tgt_dialect.build_column_comment_sql(
                                sql_schema,
                                tgt_meta.table_name,
                                tgt_col,
                                src_col.comment or "",
                            )
                        )
                        td.detail_messages.append(
                            f"字段注释变更 [{tgt_col.raw_name}]: "
                            f"{tgt_col_comment or '无'} -> {src_col_comment or '无'}"
                        )
                elif comment_changed:
                    td.alter_sqls.append(
                        tgt_dialect.build_column_comment_sql(
                            sql_schema,
                            tgt_meta.table_name,
                            tgt_col,
                            src_col.comment or "",
                        )
                    )
                    td.detail_messages.append(
                        f"字段注释变更 [{tgt_col.raw_name}]: "
                        f"{tgt_col_comment or '无'} -> {src_col_comment or '无'}"
                    )

        for col_key, tgt_col in tgt_meta.columns.items():
            if col_key not in src_meta.columns:
                td.drop_sqls.append(
                    tgt_dialect.build_drop_column_sql(
                        sql_schema, tgt_meta.table_name, tgt_col.raw_name
                    )
                )
                td.detail_messages.append(f"多余字段(高危): {tgt_col.raw_name}")

        # 2. 主键对比
        if src_meta.primary_keys != tgt_meta.primary_keys:
            pk_raw_map = {
                k: (tgt_meta.columns[k].raw_name if k in tgt_meta.columns else src_meta.columns[k].raw_name)
                for k in set(src_meta.primary_keys) | set(tgt_meta.primary_keys)
                if k in tgt_meta.columns or k in src_meta.columns
            }
            td.alter_sqls.extend(
                tgt_dialect.build_replace_pk_sql(
                    sql_schema,
                    tgt_meta.table_name,
                    tgt_meta.primary_keys,
                    src_meta.primary_keys,
                    pk_raw_map,
                )
            )
            td.detail_messages.append(
                f"主键变更: {tgt_meta.primary_keys or '无'} -> {src_meta.primary_keys or '无'}"
            )

        # 3. 索引对比（唯一索引 + 普通索引）
        tgt_index_sigs = {
            (tuple(idx.columns), idx.is_unique) for idx in tgt_meta.indexes
        }
        col_raw_map = {
            k: (tgt_meta.columns[k].raw_name if k in tgt_meta.columns else src_meta.columns[k].raw_name)
            for k in set(tgt_meta.columns.keys()) | set(src_meta.columns.keys())
        }
        for idx in src_meta.indexes:
            signature = (tuple(idx.columns), idx.is_unique)
            if signature not in tgt_index_sigs:
                td.alter_sqls.append(
                    tgt_dialect.build_create_index_sql(
                        sql_schema, tgt_meta.table_name, idx, col_raw_map
                    )
                )
                label = "缺失唯一索引" if idx.is_unique else "缺失索引"
                td.detail_messages.append(
                    f"{label}: {idx.index_name} ({', '.join(idx.columns)})"
                )
