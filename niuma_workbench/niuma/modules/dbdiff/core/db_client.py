"""统一数据库操作客户端（连接管理、元数据抓取、流式行哈希、分批回查）。"""

from __future__ import annotations

import os
from typing import Any, Dict, Iterator, List, Optional, Tuple

from niuma.modules.dbdiff.core.dialect_adapter import BaseDialect, get_dialect
from niuma.modules.dbdiff.core.models import ColumnMeta, DataSourceConfig, IndexMeta, TableMeta
from niuma.modules.dbdiff.core.value_utils import normalize_key_value


_THICK_MODE_READY = False


def _ensure_oracle_thick_mode() -> None:
    """为 Oracle 11g 等 Thin 模式不支持的版本启用 Thick 模式。

    需要本机安装 Oracle Instant Client 19+，可通过 ``ORACLE_CLIENT_LIB_DIR``
    指定目录；未指定时由 python-oracledb 在 PATH 中查找。
    """
    global _THICK_MODE_READY
    if _THICK_MODE_READY:
        return

    import oracledb

    lib_dir = (
        os.environ.get("ORACLE_CLIENT_LIB_DIR", "").strip()
        or os.environ.get("ORACLE_HOME", "").strip()
        or None
    )
    try:
        oracledb.init_oracle_client(lib_dir=lib_dir)
    except Exception as exc:  # noqa: BLE001 - 需要给出面向用户的明确指引
        raise RuntimeError(
            "目标 Oracle 数据库需要使用 Thick 模式（Thin 模式仅支持 12.1+）。"
            "请安装 Oracle Instant Client 19+ 并设置环境变量 ORACLE_CLIENT_LIB_DIR"
            "（或将其加入 PATH）；若进程已用 Thin 模式连接过其他 Oracle 实例，"
            "请在启动本工具前设置 DBDS_ORACLE_THICK=1 强制使用 Thick 模式。"
            f"底层错误：{exc}"
        ) from exc
    _THICK_MODE_READY = True


class DBClient:
    """统一封装 Oracle (Thin/Thick)、达梦 DM8、MySQL 的数据库客户端。"""

    def __init__(self, config: DataSourceConfig) -> None:
        self.config = config
        self.dialect: BaseDialect = get_dialect(config.db_type.upper().strip())
        # 使用方言的规范类型名，避免 DM/DM8 等别名影响跨库哈希策略判断
        self.db_type = self.dialect.db_type
        self._conn: Any = None
        # 数据库端 Row-Hash 是否可用（Oracle 11g 无 STANDARD_HASH 等场景会被置为 False）
        self.server_hash_ok: Optional[bool] = None

    def __enter__(self) -> "DBClient":
        self.connect()
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()

    def connect(self) -> Any:
        if self._conn is not None:
            return self._conn

        if self.db_type == "MYSQL":
            import pymysql

            self._conn = pymysql.connect(
                host=self.config.host,
                port=int(self.config.port),
                user=self.config.username,
                password=self.config.password,
                database=self.config.db_or_service or None,
                charset="utf8mb4",
                connect_timeout=10,
                read_timeout=120,
                write_timeout=120,
                autocommit=False,
            )
        elif self.db_type == "ORACLE":
            self._conn = self._connect_oracle()
        elif self.db_type == "DAMENG":
            import dmPython

            self._conn = dmPython.connect(
                user=self.config.username,
                password=self.config.password,
                server=self.config.host,
                port=int(self.config.port),
                schema=self.config.db_or_service or None,
            )
        else:
            raise ValueError(f"不支持的数据库类型: {self.config.db_type}")

        return self._conn

    def _connect_oracle(self) -> Any:
        """连接 Oracle：默认 Thin，遇到 11g 等不支持的版本时自动尝试 Thick。"""
        import oracledb

        force_thick = os.environ.get("DBDS_ORACLE_THICK", "").strip().lower() in (
            "1",
            "true",
            "yes",
        )
        if force_thick:
            _ensure_oracle_thick_mode()

        try:
            return self._connect_oracle_once(oracledb)
        except oracledb.Error as exc:
            # DPY-3010: Thin 模式不支持该数据库版本（如 11g）
            if not force_thick and "DPY-3010" in str(exc):
                _ensure_oracle_thick_mode()
                return self._connect_oracle_once(oracledb)
            raise

    def _connect_oracle_once(self, oracledb_module: Any) -> Any:
        service = self.config.db_or_service
        host = self.config.host
        port = int(self.config.port)
        dsn = f"{host}:{port}/{service}"
        try:
            return oracledb_module.connect(
                user=self.config.username,
                password=self.config.password,
                dsn=dsn,
            )
        except Exception as exc:
            if "DPY-3010" in str(exc):
                raise
            # 兼容仅配置了 SID（而非 ServiceName）的环境
            sid_dsn = oracledb_module.makedsn(host, port, sid=service)
            return oracledb_module.connect(
                user=self.config.username,
                password=self.config.password,
                dsn=sid_dsn,
            )

    def close(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception:
                pass
            finally:
                self._conn = None

    def test_connection(self) -> str:
        """测试连接并返回数据库真实版本信息。"""
        conn = self.connect()
        cur = conn.cursor()
        try:
            if self.db_type == "MYSQL":
                cur.execute("SELECT VERSION()")
                row = cur.fetchone()
                return f"MySQL {row[0]}" if row else "MySQL (Connected)"
            if self.db_type == "ORACLE":
                cur.execute("SELECT BANNER FROM V$VERSION WHERE ROWNUM = 1")
                row = cur.fetchone()
                return str(row[0]) if row else "Oracle (Connected)"
            if self.db_type in ("DAMENG", "DM", "DM8"):
                cur.execute("SELECT BANNER FROM V$VERSION WHERE ROWNUM = 1")
                row = cur.fetchone()
                return str(row[0]) if row else "DM8 (Connected)"
        finally:
            cur.close()
        return "Connected"

    def list_schemas(self) -> List[str]:
        conn = self.connect()
        cur = conn.cursor()
        try:
            sql = self.dialect.list_schemas_sql()
            try:
                cur.execute(sql)
            except Exception:
                fallback = self.dialect.list_schemas_fallback_sql()
                if not fallback:
                    raise
                cur.execute(fallback)
            return [str(r[0]) for r in cur.fetchall() if r and r[0] is not None]
        finally:
            cur.close()

    def list_tables(self, schema: str) -> List[Tuple[str, str]]:
        conn = self.connect()
        cur = conn.cursor()
        try:
            cur.execute(self.dialect.list_tables_sql(), (schema,))
            return [
                (str(r[0]), str(r[1] or ""))
                for r in cur.fetchall()
                if r and r[0] is not None
            ]
        finally:
            cur.close()

    def list_foreign_keys(self, schema: str) -> List[Tuple[str, str]]:
        """返回当前 Schema 内的外键依赖 [(子表, 父表)]，用于导出时排序。"""
        conn = self.connect()
        cur = conn.cursor()
        try:
            cur.execute(self.dialect.list_foreign_keys_sql(), (schema,))
            seen = set()
            result: List[Tuple[str, str]] = []
            for row in cur.fetchall():
                if not row or row[0] is None or row[1] is None:
                    continue
                child, parent = str(row[0]), str(row[1])
                key = (child.upper(), parent.upper())
                if key in seen:
                    continue
                seen.add(key)
                result.append((child, parent))
            return result
        finally:
            cur.close()

    def table_exists(self, schema: str, table_name: str) -> bool:
        tables = self.list_tables(schema)
        target_upper = table_name.upper()
        return any(name.upper() == target_upper for name, _ in tables)

    def get_table_meta(self, schema: str, table_name: str) -> TableMeta:
        conn = self.connect()
        table_comment: Optional[str] = None
        for tname, tcomment in self.list_tables(schema):
            if tname.upper() == table_name.upper():
                table_name = tname
                table_comment = tcomment or None
                break

        columns: Dict[str, ColumnMeta] = {}
        cur = conn.cursor()
        try:
            cur.execute(self.dialect.list_columns_sql(), (schema, table_name))
            for row in cur.fetchall():
                if self.db_type == "MYSQL":
                    raw_name, data_type, _col_type, char_len, num_prec, num_scale, is_null, default_val, comment = row
                    length = int(char_len) if char_len is not None else None
                    nullable = str(is_null).upper() == "YES"
                else:
                    raw_name, data_type, char_len, data_len, num_prec, num_scale, is_null, default_val, comment = row
                    eff_len = char_len if (char_len is not None and int(char_len) > 0) else data_len
                    length = int(eff_len) if eff_len is not None else None
                    nullable = str(is_null).upper() == "Y"

                precision = int(num_prec) if num_prec is not None else None
                scale = int(num_scale) if num_scale is not None else None
                norm_type = self.dialect.normalize_type(
                    str(data_type), length=length, precision=precision, scale=scale
                )
                norm_name = str(raw_name).upper()
                columns[norm_name] = ColumnMeta(
                    norm_name=norm_name,
                    raw_name=str(raw_name),
                    norm_type=norm_type,
                    raw_type=str(data_type),
                    length=length,
                    precision=precision,
                    scale=scale,
                    nullable=nullable,
                    default_val=str(default_val).strip() if default_val is not None else None,
                    comment=str(comment) if comment else None,
                )

            # 主键
            cur.execute(self.dialect.list_primary_keys_sql(), (schema, table_name))
            pks = [str(r[0]).upper() for r in cur.fetchall() if r and r[0] is not None]

            # 索引
            if self.db_type == "MYSQL":
                cur.execute(self.dialect.list_indexes_sql(), (schema, table_name))
            else:
                cur.execute(
                    self.dialect.list_indexes_sql(),
                    (schema, table_name, schema, table_name),
                )

            idx_map: Dict[str, Tuple[bool, List[str]]] = {}
            invalid_idx_names: set = set()
            for r in cur.fetchall():
                idx_name = str(r[0])
                if self.db_type == "MYSQL":
                    is_unique = int(r[1]) == 0
                else:
                    is_unique = str(r[1]).upper() == "UNIQUE"
                if r[2] is None:
                    # 函数索引/表达式索引无法用普通列名重建，整体跳过
                    invalid_idx_names.add(idx_name)
                    continue
                col_name = str(r[2]).upper()
                if idx_name not in idx_map:
                    idx_map[idx_name] = (is_unique, [])
                idx_map[idx_name][1].append(col_name)

            indexes = []
            for name, (uniq, cols) in idx_map.items():
                if name in invalid_idx_names:
                    continue
                # 仅保留能映射到真实字段的索引，避免生成引用隐藏列/表达式列的 DDL
                if cols and all(col in columns for col in cols):
                    indexes.append(
                        IndexMeta(index_name=name, is_unique=uniq, columns=cols)
                    )
        finally:
            cur.close()

        return TableMeta(
            schema=schema,
            table_name=table_name,
            comment=table_comment,
            primary_keys=pks,
            columns=columns,
            indexes=indexes,
        )

    def execute_ddl(self, sql: str) -> None:
        conn = self.connect()
        cur = conn.cursor()
        try:
            cur.execute(sql)
            conn.commit()
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            raise
        finally:
            cur.close()

    def get_row_count(self, schema: str, table_name: str) -> int:
        conn = self.connect()
        cur = conn.cursor()
        try:
            tbl = self.dialect.qualify_table(schema, table_name)
            cur.execute(f"SELECT COUNT(1) FROM {tbl}")
            row = cur.fetchone()
            return int(row[0]) if row else 0
        finally:
            cur.close()

    @staticmethod
    def _read_value(col_meta: ColumnMeta, raw_val: Any) -> Any:
        """读取 LOB，并把 MySQL BIT 等二进制整数类型转换为 int。"""
        if hasattr(raw_val, "read") and callable(raw_val.read):
            raw_val = raw_val.read()
        if col_meta.norm_type == "INT" and isinstance(
            raw_val, (bytes, bytearray, memoryview)
        ):
            data = bytes(raw_val)
            return int.from_bytes(data, "big") if data else 0
        return raw_val

    def iter_all_rows(
        self,
        schema: str,
        table_meta: TableMeta,
        batch_size: int = 500,
        col_names: Optional[List[str]] = None,
    ) -> Iterator[Dict[str, Any]]:
        """流式读取整表行数据，返回 {norm_col_name: val}。

        ``col_names`` 可指定只读取部分标准化列名，用于 Python 侧行签名计算。
        """
        if col_names is not None:
            col_metas = [
                table_meta.columns[k] for k in col_names if k in table_meta.columns
            ]
        else:
            col_metas = list(table_meta.columns.values())
        if not col_metas:
            return
        select_list = ", ".join(self.dialect.quote_ident(c.raw_name) for c in col_metas)
        tbl = self.dialect.qualify_table(schema, table_meta.table_name)
        sql = f"SELECT {select_list} FROM {tbl}"

        conn = self.connect()
        cur = conn.cursor()
        try:
            cur.execute(sql)
            while True:
                rows = cur.fetchmany(batch_size)
                if not rows:
                    break
                for row in rows:
                    row_dict: Dict[str, Any] = {}
                    for col_meta, raw_val in zip(col_metas, row):
                        row_dict[col_meta.norm_name] = self._read_value(
                            col_meta, raw_val
                        )
                    yield row_dict
        finally:
            cur.close()

    def iter_row_hashes(
        self,
        schema: str,
        table_meta: TableMeta,
        pk_cols: List[str],
        hash_col_names: Optional[List[str]] = None,
        batch_size: int = 5000,
    ) -> Iterator[Tuple[Tuple[Any, ...], str]]:
        """流式读取数据库端 Row-Hash 结果，返回 (pk_tuple, row_hash_upper)。"""
        pk_metas = [table_meta.columns[k] for k in pk_cols if k in table_meta.columns]
        if hash_col_names:
            hash_metas = [
                table_meta.columns[k] for k in hash_col_names if k in table_meta.columns
            ]
        else:
            hash_metas = list(table_meta.columns.values())

        sql = self.dialect.build_row_hash_sql(
            schema, table_meta.table_name, pk_metas, hash_metas
        )
        conn = self.connect()
        cur = conn.cursor()
        try:
            cur.execute(sql)
            pk_len = len(pk_metas)
            while True:
                rows = cur.fetchmany(batch_size)
                if not rows:
                    break
                for row in rows:
                    pk_tuple = tuple(
                        normalize_key_value(v, meta)
                        for v, meta in zip(row[:pk_len], pk_metas)
                    )
                    row_hash = str(row[pk_len] or "").upper()
                    yield pk_tuple, row_hash
        finally:
            cur.close()

    def fetch_rows_by_pks(
        self,
        schema: str,
        table_meta: TableMeta,
        pk_cols: List[str],
        pk_values: List[Tuple[Any, ...]],
        select_cols: Optional[List[str]] = None,
    ) -> Dict[Tuple[Any, ...], Dict[str, Any]]:
        """按主键批次从数据库中回查完整行数据，返回 {pk_tuple: {norm_col_name: val}}。"""
        if not pk_values:
            return {}

        if select_cols:
            col_names = list(select_cols)
            # 回查结果需要主键列来重建 Key；即使调用方未显式选择也必须补齐
            for pk_name in pk_cols:
                if pk_name not in col_names and pk_name in table_meta.columns:
                    col_names.append(pk_name)
            col_metas = [
                table_meta.columns[k] for k in col_names if k in table_meta.columns
            ]
        else:
            col_metas = list(table_meta.columns.values())

        pk_metas = [table_meta.columns[k] for k in pk_cols if k in table_meta.columns]
        if len(pk_metas) != len(pk_cols):
            missing = [k for k in pk_cols if k not in table_meta.columns]
            raise ValueError(f"主键列不存在于表 {table_meta.table_name}: {missing}")
        select_list = ", ".join(self.dialect.quote_ident(c.raw_name) for c in col_metas)
        tbl = self.dialect.qualify_table(schema, table_meta.table_name)

        params: List[Any] = []
        if len(pk_metas) == 1:
            pk_q = self.dialect.quote_ident(pk_metas[0].raw_name)
            ph_list: List[str] = []
            has_null = False
            idx = 1
            for pk_tuple in pk_values:
                if pk_tuple[0] is None:
                    has_null = True
                    continue
                ph_list.append(self.dialect.placeholder(idx))
                params.append(pk_tuple[0])
                idx += 1
            or_parts: List[str] = []
            if ph_list:
                or_parts.append(f"{pk_q} IN ({', '.join(ph_list)})")
            if has_null:
                or_parts.append(f"{pk_q} IS NULL")
            where_clause = " OR ".join(or_parts) if or_parts else "1 = 0"
        else:
            or_clauses = []
            idx = 1
            for pk_tuple in pk_values:
                and_parts = []
                for pk_meta, val in zip(pk_metas, pk_tuple):
                    col_q = self.dialect.quote_ident(pk_meta.raw_name)
                    if val is None:
                        and_parts.append(f"{col_q} IS NULL")
                    else:
                        and_parts.append(
                            f"{col_q} = {self.dialect.placeholder(idx)}"
                        )
                        params.append(val)
                        idx += 1
                or_clauses.append(f"({' AND '.join(and_parts)})")
            where_clause = " OR ".join(or_clauses)

        sql = f"SELECT {select_list} FROM {tbl} WHERE {where_clause}"
        conn = self.connect()
        cur = conn.cursor()
        result: Dict[Tuple[Any, ...], Dict[str, Any]] = {}
        try:
            cur.execute(sql, params)
            for row in cur.fetchall():
                row_dict: Dict[str, Any] = {}
                for col_meta, raw_val in zip(col_metas, row):
                    row_dict[col_meta.norm_name] = self._read_value(
                        col_meta, raw_val
                    )
                pk_key = tuple(
                    normalize_key_value(row_dict[k], meta)
                    for k, meta in zip(pk_cols, pk_metas)
                )
                result[pk_key] = row_dict
        finally:
            cur.close()
        return result
