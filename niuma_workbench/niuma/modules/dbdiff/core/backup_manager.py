"""模块一引擎：版本快照备份管理（表名超长哈希映射、整库独立备份与自动注册数据源、快照清理）。"""

from __future__ import annotations

import hashlib
import re
from typing import Callable, Dict, List, Optional, Tuple

from niuma.modules.dbdiff.config.local_store import LocalStore
from niuma.modules.dbdiff.core.db_client import DBClient
from niuma.modules.dbdiff.core.models import BackupVersionRecord, DataSourceConfig, IndexMeta


LogCallback = Optional[Callable[[str], None]]


def _identifier_limit(db_type: str) -> int:
    """返回数据库对象名长度上限。

    Oracle 标准模式为 30 字节；达梦 DM7/DM8 表名等标识符上限为 128 字节；
    MySQL 为 64 字符。注意达梦用的是字节数，这里按 ASCII 名称估算。
    """
    key = (db_type or "").upper().strip()
    if key == "ORACLE":
        return 30
    if key in ("DAMENG", "DM", "DM8"):
        return 128
    return 64


_BAK_MARKER = "_BAK_"


def _shorten_identifier(
    base: str,
    clean_version: str,
    limit: int,
    upper: bool = False,
) -> str:
    """生成 `{base}_BAK_{version}` 名称；超长时压缩，但始终保留 _BAK_ 标记。

    超长格式为 `{base 前缀}_BAK_{4 位哈希}_{版本尾 12 位}`，哈希取自完整
    `{base}_{version}`，既保证不同表/版本不会重名，也保证名字一眼能认出是备份。
    """
    candidate = f"{base}{_BAK_MARKER}{clean_version}"
    if len(candidate) <= limit:
        return candidate.upper() if upper else candidate

    hash4 = hashlib.md5(
        f"{base}_{clean_version}".encode("utf-8")
    ).hexdigest()[:4].upper()
    version_tail = clean_version[-12:] if len(clean_version) > 12 else clean_version
    suffix = f"{_BAK_MARKER}{hash4}_{version_tail}"
    prefix_budget = limit - len(suffix)
    if prefix_budget < 1:
        # 极端上限下先舍弃版本尾，仍保留 _BAK_ 与哈希
        suffix = f"{_BAK_MARKER}{hash4}"
        prefix_budget = max(limit - len(suffix), 0)
    shortened = f"{base[:prefix_budget]}{suffix}"[:limit]
    return shortened.upper() if upper else shortened


def generate_backup_table_name(
    source_table: str,
    version_tag: str,
    db_type: str,
) -> str:
    """生成快照备份表名，统一为 `{源表}_BAK_{版本}`。

    长度上限：Oracle 30 字节（避免 ORA-00972: identifier is too long），
    达梦 DM7/DM8 128 字节，MySQL 64 字符。超出上限时压缩源表名前缀并
    追加哈希，但始终保留 `_BAK_` 标记。
    """
    clean_version = re.sub(r"[^A-Za-z0-9_]", "_", version_tag.strip())
    clean_version = re.sub(r"_+", "_", clean_version).strip("_") or "V1"
    return _shorten_identifier(
        source_table,
        clean_version=clean_version,
        limit=_identifier_limit(db_type),
    )


def generate_backup_schema_name(
    source_schema: str,
    version_tag: str,
    db_type: str,
) -> str:
    """生成独立备份库/Schema 名称，统一为 `{源库}_BAK_{版本}`。

    长度上限：Oracle 30 字节，达梦 DM7/DM8 128 字节，MySQL 64 字符；
    超长时与备份表名采用相同的压缩规则，始终保留 `_BAK_` 标记。
    """
    clean_version = re.sub(r"[^A-Za-z0-9_]", "_", version_tag.strip())
    clean_version = re.sub(r"_+", "_", clean_version).strip("_") or "V1"
    key = (db_type or "").upper().strip()
    upper = key in ("ORACLE", "DAMENG", "DM", "DM8")
    return _shorten_identifier(
        source_schema,
        clean_version=clean_version,
        limit=_identifier_limit(db_type),
        upper=upper,
    )


class BackupManager:
    """版本快照备份与清理管理器。"""

    def __init__(self, store: LocalStore) -> None:
        self.store = store

    def create_snapshot_backup(
        self,
        ds: DataSourceConfig,
        schema_name: str,
        tables: List[str],
        version_tag: str,
        remark: str = "",
        overwrite: bool = True,
        log_cb: LogCallback = None,
    ) -> List[BackupVersionRecord]:
        """批量创建同库表快照备份并写入本地 SQLite 映射表。"""
        if not version_tag.strip():
            raise ValueError("版本号不能为空")
        if not tables:
            raise ValueError("请至少选择一张需要备份的表")
        if ds.id is None:
            raise ValueError("数据源尚未保存，无法记录版本快照")

        results: List[BackupVersionRecord] = []
        with DBClient(ds) as client:
            dialect = client.dialect
            for idx, src_table in enumerate(tables, start=1):
                backup_table = generate_backup_table_name(
                    src_table, version_tag, ds.db_type
                )
                # 兼容旧版本命名：旧版超长名不含 _BAK_ 且与新版不同。覆盖策略下
                # 先清理旧表，跳过策略则沿用旧表，避免升级后留下无人管理的孤儿备份。
                legacy = self.store.get_backup_record(
                    ds.id, schema_name, version_tag.strip(), src_table
                )
                if (
                    legacy
                    and legacy.backup_table
                    and legacy.backup_table != backup_table
                    and "." not in legacy.backup_table
                    and client.table_exists(schema_name, legacy.backup_table)
                ):
                    if overwrite:
                        client.execute_ddl(
                            f"DROP TABLE {dialect.qualify_table(schema_name, legacy.backup_table)}"
                        )
                        if log_cb:
                            log_cb(f"  已清理旧命名备份表 {legacy.backup_table}")
                    else:
                        backup_table = legacy.backup_table
                        if log_cb:
                            log_cb(
                                f"  沿用旧命名备份表 {backup_table}（跳过策略）"
                            )
                if log_cb:
                    log_cb(
                        f"[{idx}/{len(tables)}] 正在备份 {schema_name}.{src_table} -> {backup_table} ..."
                    )

                exists = client.table_exists(schema_name, backup_table)
                if exists:
                    if overwrite:
                        drop_sql = f"DROP TABLE {dialect.qualify_table(schema_name, backup_table)}"
                        client.execute_ddl(drop_sql)
                        if log_cb:
                            log_cb(f"  已覆盖清理旧备份表 {backup_table}")
                    else:
                        if log_cb:
                            log_cb(f"  备份表 {backup_table} 已存在，按策略跳过")
                        existing = self.store.get_backup_record(
                            ds.id, schema_name, version_tag, src_table
                        )
                        if existing:
                            results.append(existing)
                        continue

                src_qual = dialect.qualify_table(schema_name, src_table)
                bak_qual = dialect.qualify_table(schema_name, backup_table)
                create_sql = f"CREATE TABLE {bak_qual} AS SELECT * FROM {src_qual}"
                client.execute_ddl(create_sql)

                row_count = client.get_row_count(schema_name, backup_table)
                record = BackupVersionRecord(
                    id=None,
                    version_tag=version_tag.strip(),
                    remark=remark.strip(),
                    datasource_id=ds.id,
                    schema_name=schema_name,
                    source_table=src_table,
                    backup_table=backup_table,
                    row_count=row_count,
                )
                self.store.upsert_backup_record(record)
                results.append(record)
                if log_cb:
                    log_cb(f"  备份完成：{backup_table}（{row_count} 行）")

        return results

    def create_full_schema_backup_as_datasource(
        self,
        ds: DataSourceConfig,
        schema_name: str,
        tables: Optional[List[str]],
        version_tag: str,
        remark: str = "",
        overwrite: bool = True,
        log_cb: LogCallback = None,
    ) -> Tuple[DataSourceConfig, List[BackupVersionRecord]]:
        """整库（独立备份 Schema/Database）备份，并自动注册为新的数据源配置。

        - MySQL：创建独立 Database，使用 `CREATE TABLE ... LIKE ...` + `INSERT INTO ... SELECT *`
          完整保留主键、索引、类型与注释（账号需具备 CREATE DATABASE 及新库读写权限）。
        - 达梦 DM8：创建独立 Schema，复制表数据并重建原表主键约束。
        - Oracle：创建独立用户 Schema（需当前账号具备 CREATE USER 权限），随后切换到该
          备份账号执行建表/复制，避免依赖 CREATE ANY TABLE；同时双向授权，保证原账号
          仍可读取备份表用于历史版本对比。
        """
        if not version_tag.strip():
            raise ValueError("版本号不能为空")
        if ds.id is None:
            raise ValueError("数据源尚未保存，无法记录版本快照")

        backup_schema = generate_backup_schema_name(schema_name, version_tag, ds.db_type)
        records: List[BackupVersionRecord] = []
        backup_client: Optional[DBClient] = None

        with DBClient(ds) as source_client:
            db_type = source_client.db_type

            if not tables:
                tables = [name for name, _ in source_client.list_tables(schema_name)]
            if not tables:
                raise ValueError(f"Schema {schema_name} 下没有可备份的表")

            if log_cb:
                log_cb(f"正在准备独立备份库/Schema：{backup_schema} ...")

            self._ensure_backup_schema(
                source_client, backup_schema, ds.username, ds.password
            )

            if db_type == "ORACLE":
                # 备份账号需要能读取源表，才能在自己的 Schema 下执行 CTAS
                self._grant_source_select(
                    source_client, schema_name, backup_schema, tables
                )
                backup_client = DBClient(
                    DataSourceConfig(
                        id=None,
                        conn_name=f"[备份] {ds.conn_name}_{backup_schema}",
                        db_type=ds.db_type,
                        host=ds.host,
                        port=ds.port,
                        db_or_service=ds.db_or_service,
                        username=backup_schema,
                        password=ds.password,
                        default_schema=backup_schema,
                    )
                )
                backup_client.connect()

            client = backup_client or source_client
            dialect = client.dialect
            try:
                for idx, tbl in enumerate(tables, start=1):
                    if log_cb:
                        log_cb(
                            f"[{idx}/{len(tables)}] 正在整库备份 {schema_name}.{tbl} -> {backup_schema}.{tbl} ..."
                        )
                    exists = client.table_exists(backup_schema, tbl)
                    if exists:
                        if overwrite:
                            client.execute_ddl(
                                f"DROP TABLE {dialect.qualify_table(backup_schema, tbl)}"
                            )
                        else:
                            if log_cb:
                                log_cb(f"  表 {backup_schema}.{tbl} 已存在，按策略跳过")
                            if db_type == "ORACLE":
                                self._grant_backup_select(
                                    client, backup_schema, tbl, ds.username, log_cb
                                )
                            continue

                    src_qual = source_client.dialect.qualify_table(schema_name, tbl)
                    bak_qual = dialect.qualify_table(backup_schema, tbl)

                    if db_type == "MYSQL":
                        client.execute_ddl(f"CREATE TABLE {bak_qual} LIKE {src_qual}")
                        client.execute_ddl(f"INSERT INTO {bak_qual} SELECT * FROM {src_qual}")
                    else:
                        client.execute_ddl(
                            f"CREATE TABLE {bak_qual} AS SELECT * FROM {src_qual}"
                        )
                        # CTAS 不继承默认值/NOT NULL/索引/注释，需按源表元数据补齐，
                        # 否则刚备份完做 DDL 对比会误报大量结构差异。
                        self._sync_oracle_dm_table_metadata(
                            backup_client=client,
                            source_client=source_client,
                            source_schema=schema_name,
                            source_table=tbl,
                            backup_schema=backup_schema,
                            backup_table=tbl,
                            log_cb=log_cb,
                        )

                    if db_type == "ORACLE":
                        # 原账号仍需要通过版本快照数据源回读备份表
                        self._grant_backup_select(
                            client, backup_schema, tbl, ds.username, log_cb
                        )

                    row_count = client.get_row_count(backup_schema, tbl)
                    rec = BackupVersionRecord(
                        id=None,
                        version_tag=version_tag.strip(),
                        remark=remark.strip(),
                        datasource_id=ds.id,
                        schema_name=schema_name,
                        source_table=tbl,
                        backup_table=f"{backup_schema}.{tbl}",
                        row_count=row_count,
                    )
                    self.store.upsert_backup_record(rec)
                    records.append(rec)
            finally:
                if backup_client is not None:
                    backup_client.close()

        # 自动注册/更新到数据源配置（Oracle 使用备份账号本身，避免读取权限缺失）
        conn_name = f"[备份] {ds.conn_name}_{backup_schema}"
        existing_ds = self.store.get_datasource_by_name(conn_name)
        new_ds = DataSourceConfig(
            id=existing_ds.id if existing_ds else None,
            conn_name=conn_name,
            db_type=ds.db_type,
            host=ds.host,
            port=ds.port,
            db_or_service=backup_schema if db_type == "MYSQL" else ds.db_or_service,
            username=backup_schema if db_type == "ORACLE" else ds.username,
            password=ds.password,
            default_schema=backup_schema,
        )
        self.store.save_datasource(new_ds)
        if log_cb:
            log_cb(
                f"已自动将备份库注册为数据源：{new_ds.conn_name}（默认 Schema: {backup_schema}）"
            )
        return new_ds, records

    def _sync_oracle_dm_table_metadata(
        self,
        backup_client: DBClient,
        source_client: DBClient,
        source_schema: str,
        source_table: str,
        backup_schema: str,
        backup_table: str,
        log_cb: LogCallback = None,
    ) -> None:
        """补齐 CTAS 备份表缺失的默认值、NOT NULL、主键、索引与注释。

        CTAS 只复制列与数据，不会继承 DEFAULT/NOT NULL/索引/注释。这里按源表
        元数据逐项补齐；任一项失败只记录警告，不影响已经完成的数据备份。
        """
        dialect = backup_client.dialect

        def _warn(message: str) -> None:
            if log_cb:
                log_cb(f"  警告：备份表 {backup_schema}.{backup_table} {message}")

        try:
            src_meta = source_client.get_table_meta(source_schema, source_table)
            bak_meta = backup_client.get_table_meta(backup_schema, backup_table)
        except Exception as exc:
            _warn(f"元数据读取失败，跳过结构补齐: {exc}")
            return

        bak_qual = dialect.qualify_table(backup_schema, backup_table)

        # 1. 列 DEFAULT 与 NOT NULL
        for col_key, src_col in src_meta.columns.items():
            bak_col = bak_meta.columns.get(col_key)
            if bak_col is None:
                continue
            src_default = (src_col.default_val or "").strip()
            bak_default = (bak_col.default_val or "").strip()
            default_changed = src_default != bak_default
            nullable_changed = src_col.nullable != bak_col.nullable
            if not (default_changed or nullable_changed):
                continue
            clauses: List[str] = []
            if default_changed:
                clauses.append(f"DEFAULT {src_default}" if src_default else "DEFAULT NULL")
            if nullable_changed:
                clauses.append("NOT NULL" if not src_col.nullable else "NULL")
            if not clauses:
                continue
            sql = (
                f"ALTER TABLE {bak_qual} MODIFY "
                f"({dialect.quote_ident(bak_col.raw_name)} {' '.join(clauses)})"
            )
            try:
                backup_client.execute_ddl(sql)
            except Exception as exc:
                _warn(f"列 {bak_col.raw_name} 默认值/NULL 约束补齐失败: {exc}")

        # 2. 主键约束
        if src_meta.primary_keys != bak_meta.primary_keys:
            pk_raw_map = {
                k: (
                    bak_meta.columns[k].raw_name
                    if k in bak_meta.columns
                    else src_meta.columns[k].raw_name
                )
                for k in set(src_meta.primary_keys) | set(bak_meta.primary_keys)
                if k in bak_meta.columns or k in src_meta.columns
            }
            try:
                for stmt in dialect.build_replace_pk_sql(
                    backup_schema,
                    backup_table,
                    bak_meta.primary_keys,
                    src_meta.primary_keys,
                    pk_raw_map,
                ):
                    backup_client.execute_ddl(stmt.rstrip(";"))
            except Exception as exc:
                _warn(f"主键约束补齐失败: {exc}")

        # 3. 索引（唯一约束/唯一索引优先，再普通索引）
        bak_index_sigs = {
            (tuple(idx.columns), idx.is_unique) for idx in bak_meta.indexes
        }
        col_raw_map = {
            k: (
                bak_meta.columns[k].raw_name
                if k in bak_meta.columns
                else src_meta.columns[k].raw_name
            )
            for k in set(src_meta.columns.keys()) | set(bak_meta.columns.keys())
        }
        unique_constraints = self._get_unique_constraint_map(
            source_client, source_schema, source_table
        )
        for idx in sorted(
            src_meta.indexes, key=lambda item: (not item.is_unique, item.index_name)
        ):
            signature = (tuple(idx.columns), idx.is_unique)
            if signature in bak_index_sigs:
                continue

            # 达梦中唯一约束的底层索引名通常是系统生成的 INDEXxxxx，
            # 不能跨 Schema 复用为普通唯一索引；这类索引按唯一约束重建。
            if idx.is_unique and idx.index_name.upper() in unique_constraints:
                constraint_name = unique_constraints[idx.index_name.upper()]
                cols = ", ".join(
                    dialect.quote_ident(col_raw_map.get(c, c)) for c in idx.columns
                )
                sql = (
                    f"ALTER TABLE {bak_qual} ADD CONSTRAINT "
                    f"{dialect.quote_ident(constraint_name)} UNIQUE ({cols})"
                )
                try:
                    backup_client.execute_ddl(sql)
                    bak_index_sigs.add(signature)
                except Exception as first_exc:
                    fallback_constraint = self._fallback_object_name(
                        "UQ",
                        backup_schema,
                        backup_table,
                        f"{idx.index_name}.{','.join(idx.columns)}",
                    )
                    retry_sql = (
                        f"ALTER TABLE {bak_qual} ADD CONSTRAINT "
                        f"{dialect.quote_ident(fallback_constraint)} UNIQUE ({cols})"
                    )
                    try:
                        backup_client.execute_ddl(retry_sql)
                        bak_index_sigs.add(signature)
                        _warn(
                            f"唯一约束 {constraint_name} 创建失败，"
                            f"已改用 {fallback_constraint}: {first_exc}"
                        )
                    except Exception as second_exc:
                        _warn(
                            f"唯一约束 {constraint_name} 补齐失败: {first_exc}; "
                            f"备用约束 {fallback_constraint} 仍失败: {second_exc}"
                        )
                continue

            try:
                sql = self._build_index_sql(
                    dialect, backup_schema, backup_table, idx, col_raw_map
                )
                backup_client.execute_ddl(sql.rstrip(";"))
                bak_index_sigs.add(signature)
            except Exception as first_exc:
                # 达梦系统生成的 INDEXxxxx 名称可能已被源 Schema 占用，
                # 使用哈希生成的备用名重试一次。
                fallback = IndexMeta(
                    index_name=self._fallback_object_name(
                        "IT",
                        backup_schema,
                        backup_table,
                        f"{idx.index_name}.{','.join(idx.columns)}",
                    ),
                    is_unique=idx.is_unique,
                    columns=list(idx.columns),
                )
                try:
                    sql = self._build_index_sql(
                        dialect, backup_schema, backup_table, fallback, col_raw_map
                    )
                    backup_client.execute_ddl(sql.rstrip(";"))
                    bak_index_sigs.add(signature)
                    _warn(
                        f"索引 {idx.index_name} 使用源名称创建失败，"
                        f"已改用备用名 {fallback.index_name}: {first_exc}"
                    )
                except Exception as second_exc:
                    _warn(
                        f"索引 {idx.index_name} 补齐失败: {first_exc}; "
                        f"备用名 {fallback.index_name} 仍失败: {second_exc}"
                    )

        # 4. 表注释
        src_table_comment = (src_meta.comment or "").strip()
        bak_table_comment = (bak_meta.comment or "").strip()
        if src_table_comment != bak_table_comment:
            try:
                sql = dialect.build_table_comment_sql(
                    backup_schema, backup_table, src_meta.comment or ""
                )
                backup_client.execute_ddl(sql.rstrip(";"))
            except Exception as exc:
                _warn(f"表注释补齐失败: {exc}")

        # 5. 字段注释
        for col_key, src_col in src_meta.columns.items():
            bak_col = bak_meta.columns.get(col_key)
            if bak_col is None:
                continue
            src_col_comment = (src_col.comment or "").strip()
            bak_col_comment = (bak_col.comment or "").strip()
            if src_col_comment == bak_col_comment:
                continue
            try:
                sql = dialect.build_column_comment_sql(
                    backup_schema,
                    backup_table,
                    bak_col,
                    src_col.comment or "",
                )
                backup_client.execute_ddl(sql.rstrip(";"))
            except Exception as exc:
                _warn(f"字段 {bak_col.raw_name} 注释补齐失败: {exc}")

    @staticmethod
    def _build_index_sql(
        dialect: object,
        backup_schema: str,
        backup_table: str,
        index: IndexMeta,
        col_raw_map: Dict[str, str],
    ) -> str:
        if index.is_unique:
            return dialect.build_create_unique_index_sql(
                backup_schema, backup_table, index, col_raw_map
            )
        return dialect.build_create_index_sql(
            backup_schema, backup_table, index, col_raw_map
        )

    @staticmethod
    def _fallback_object_name(
        prefix: str,
        backup_schema: str,
        backup_table: str,
        seed: str,
    ) -> str:
        digest = hashlib.md5(
            f"{backup_schema}.{backup_table}.{seed}".encode("utf-8")
        ).hexdigest()[:12].upper()
        # 使用纯 ASCII 短名，避免 Oracle 的 30 字节标识符限制
        return f"{prefix}_{digest}"

    @staticmethod
    def _get_unique_constraint_map(
        source_client: DBClient,
        source_schema: str,
        source_table: str,
    ) -> Dict[str, str]:
        """返回 {底层索引名: 唯一约束名}，用于在备份库按约束重建。"""
        try:
            conn = source_client.connect()
            cur = conn.cursor()
            try:
                cur.execute(
                    "SELECT INDEX_NAME, CONSTRAINT_NAME FROM ALL_CONSTRAINTS "
                    "WHERE OWNER = :1 AND TABLE_NAME = :2 "
                    "AND CONSTRAINT_TYPE = 'U'",
                    (source_schema, source_table),
                )
                mapping: Dict[str, str] = {}
                for row in cur.fetchall():
                    if row and row[0] and row[1]:
                        mapping[str(row[0]).upper()] = str(row[1])
                return mapping
            finally:
                cur.close()
        except Exception:
            # 元数据权限不足或视图差异时退化为普通唯一索引重建
            return {}

    @staticmethod
    def _grant_source_select(
        client: DBClient,
        schema_name: str,
        backup_user: str,
        tables: List[str],
    ) -> None:
        """把源表 SELECT 权限授予 Oracle 备份账号（需表 Owner 或授权管理员）。"""
        dialect = client.dialect
        grantee = dialect.quote_ident(backup_user.upper())
        for tbl in tables:
            obj = dialect.qualify_table(schema_name, tbl)
            try:
                client.execute_ddl(f"GRANT SELECT ON {obj} TO {grantee}")
            except Exception as exc:
                raise RuntimeError(
                    f"无法将源表 {schema_name}.{tbl} 的 SELECT 权限授予备份账号 "
                    f"{backup_user}。请使用表 Owner 或具备 GRANT ANY OBJECT "
                    "PRIVILEGE 的账号执行整库备份。"
                ) from exc

    @staticmethod
    def _grant_backup_select(
        client: DBClient,
        backup_schema: str,
        table_name: str,
        grantee: str,
        log_cb: LogCallback = None,
    ) -> None:
        """把备份表的只读权限授予原账号，供历史版本增量对比回读。"""
        dialect = client.dialect
        try:
            client.execute_ddl(
                f"GRANT SELECT ON {dialect.qualify_table(backup_schema, table_name)} "
                f"TO {dialect.quote_ident(grantee.upper())}"
            )
        except Exception as exc:
            if log_cb:
                log_cb(
                    f"  警告：未能将备份表 {backup_schema}.{table_name} 的只读权限"
                    f"授予原账号 {grantee}: {exc}"
                )

    @staticmethod
    def _ensure_backup_schema(
        client: DBClient,
        backup_schema: str,
        username: str,
        password: str,
    ) -> None:
        db_type = client.db_type
        q_schema = client.dialect.quote_ident(backup_schema)
        if db_type == "MYSQL":
            client.execute_ddl(f"CREATE DATABASE IF NOT EXISTS {q_schema}")
            return

        existing_schemas = {s.upper() for s in client.list_schemas()}
        if backup_schema.upper() in existing_schemas:
            return

        if db_type in ("DAMENG", "DM", "DM8"):
            q_user = client.dialect.quote_ident(username.upper())
            client.execute_ddl(f"CREATE SCHEMA {q_schema} AUTHORIZATION {q_user}")
        elif db_type == "ORACLE":
            esc_pwd = password.replace('"', '""')
            client.execute_ddl(f'CREATE USER {q_schema} IDENTIFIED BY "{esc_pwd}"')
            client.execute_ddl(
                f"GRANT CONNECT, RESOURCE, UNLIMITED TABLESPACE TO {q_schema}"
            )

    def delete_version_snapshot(
        self,
        ds: DataSourceConfig,
        schema_name: str,
        version_tag: str,
        log_cb: LogCallback = None,
    ) -> Tuple[int, int]:
        """删除指定版本快照：清理数据库内的备份表及本地 SQLite 记录。"""
        if ds.id is None:
            return 0, 0
        records = self.store.list_backup_tables(ds.id, schema_name, version_tag)
        dropped = 0
        with DBClient(ds) as client:
            dialect = client.dialect
            for rec in records:
                try:
                    if "." in rec.backup_table:
                        b_schema, b_tbl = rec.backup_table.split(".", 1)
                    else:
                        b_schema, b_tbl = schema_name, rec.backup_table
                    if client.table_exists(b_schema, b_tbl):
                        drop_sql = f"DROP TABLE {dialect.qualify_table(b_schema, b_tbl)}"
                        client.execute_ddl(drop_sql)
                        dropped += 1
                        if log_cb:
                            log_cb(f"已删除备份表 {b_schema}.{b_tbl}")
                except Exception as exc:
                    if log_cb:
                        log_cb(f"删除备份表 {rec.backup_table} 失败（已忽略）: {exc}")

        self.store.delete_backup_version(ds.id, schema_name, version_tag)
        return dropped, len(records)

    def delete_backup_schema(
        self,
        backup_ds: DataSourceConfig,
        source_ds: Optional[DataSourceConfig] = None,
        log_cb: LogCallback = None,
    ) -> None:
        """删除整库备份创建的独立备份库/Schema（Oracle 为备份用户）。

        只允许删除自动注册的 [备份] 数据源，避免误删普通 Schema。
        优先使用源数据源连接执行 DDL（Oracle 需要源账号 DROP USER 权限）。
        """
        if not (backup_ds.conn_name or "").startswith("[备份] "):
            raise ValueError(
                "只能删除由整库备份自动注册的 [备份] 数据源。"
            )
        backup_schema = (
            backup_ds.default_schema or backup_ds.db_or_service or ""
        ).strip()
        if not backup_schema:
            raise ValueError("备份数据源未配置备份 Schema/库名。")
        db_type = (backup_ds.db_type or "").upper()
        if db_type == "ORACLE" and source_ds is None:
            raise ValueError(
                "删除 Oracle 备份用户需要源数据源连接，"
                "但未找到对应的版本记录。"
            )
        target_ds = source_ds or backup_ds
        if log_cb:
            log_cb(f"正在删除备份库/Schema {backup_schema} ...")

        with DBClient(target_ds) as client:
            q_schema = client.dialect.quote_ident(backup_schema)
            if db_type == "MYSQL":
                client.execute_ddl(f"DROP DATABASE IF EXISTS {q_schema}")
            elif db_type == "ORACLE":
                client.execute_ddl(f"DROP USER {q_schema} CASCADE")
            else:
                try:
                    client.execute_ddl(f"DROP SCHEMA {q_schema} CASCADE")
                except Exception:
                    # 某些达梦版本不支持 CASCADE：退化为先删表再删 Schema
                    with DBClient(target_ds) as fallback:
                        for table, _ in fallback.list_tables(backup_schema):
                            fallback.execute_ddl(
                                "DROP TABLE "
                                + fallback.dialect.qualify_table(
                                    backup_schema, table
                                )
                            )
                        fallback.execute_ddl(f"DROP SCHEMA {q_schema}")
        if log_cb:
            log_cb(f"已删除备份库/Schema {backup_schema}。")
