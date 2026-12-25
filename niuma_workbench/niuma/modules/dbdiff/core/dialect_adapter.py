"""多数据库方言适配器（Oracle / 达梦 DM8 / MySQL）。"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Dict, List, Optional, Tuple

from niuma.modules.dbdiff.core.models import ColumnMeta, IndexMeta, TableMeta


class BaseDialect(ABC):
    """数据库方言抽象基类。"""

    db_type: str = ""

    @abstractmethod
    def quote_ident(self, identifier: str) -> str:
        """包裹标识符（表名、列名、Schema名）。"""

    def qualify_table(self, schema: str, table_name: str) -> str:
        if schema:
            return f"{self.quote_ident(schema)}.{self.quote_ident(table_name)}"
        return self.quote_ident(table_name)

    @abstractmethod
    def placeholder(self, index: int) -> str:
        """返回参数占位符（index 从 1 开始）。"""

    @abstractmethod
    def list_schemas_sql(self) -> str:
        """查询所有可用 Schema / Database 的 SQL。"""

    def list_schemas_fallback_sql(self) -> Optional[str]:
        return None

    @abstractmethod
    def list_tables_sql(self) -> str:
        """查询指定 Schema 下所有基表及注释的 SQL。"""

    @abstractmethod
    def list_columns_sql(self) -> str:
        """查询指定表所有列元数据的 SQL。"""

    @abstractmethod
    def list_primary_keys_sql(self) -> str:
        """查询指定表主键列名的 SQL（按位置排序）。"""

    @abstractmethod
    def list_indexes_sql(self) -> str:
        """查询指定表索引信息的 SQL。"""

    @abstractmethod
    def list_foreign_keys_sql(self) -> str:
        """查询当前 Schema 内 (子表, 父表) 外键依赖的 SQL。"""

    @abstractmethod
    def normalize_type(
        self,
        raw_type: str,
        length: Optional[int] = None,
        precision: Optional[int] = None,
        scale: Optional[int] = None,
    ) -> str:
        """将原生数据类型映射为标准化基础类型：STRING/INT/DECIMAL/DATETIME/CLOB/BLOB。"""

    @abstractmethod
    def map_column_ddl_type(self, col: ColumnMeta) -> str:
        """将 ColumnMeta 映射为当前目标方言的原生 DDL 类型字符串。"""

    @abstractmethod
    def build_row_hash_sql(
        self,
        schema: str,
        table_name: str,
        pk_cols: List[ColumnMeta],
        hash_cols: List[ColumnMeta],
    ) -> str:
        """生成数据库端 Row-Hash 查询 SQL。"""

    @abstractmethod
    def build_create_table_sql(
        self,
        schema: str,
        table_meta: TableMeta,
    ) -> List[str]:
        """生成建表 DDL 语句列表（含注释）。"""

    @abstractmethod
    def build_add_column_sql(
        self,
        schema: str,
        table_name: str,
        col: ColumnMeta,
    ) -> List[str]:
        """生成新增字段 DDL 语句列表。"""

    @abstractmethod
    def build_modify_column_sql(
        self,
        schema: str,
        table_name: str,
        target_col: ColumnMeta,
        source_col: ColumnMeta,
        include_nullability: bool,
    ) -> List[str]:
        """生成修改字段属性 DDL 语句列表。"""

    def build_drop_column_sql(self, schema: str, table_name: str, col_name: str) -> str:
        return f"-- ALTER TABLE {self.qualify_table(schema, table_name)} DROP COLUMN {self.quote_ident(col_name)};"

    def build_drop_table_sql(self, schema: str, table_name: str) -> str:
        return f"-- DROP TABLE {self.qualify_table(schema, table_name)};"

    @abstractmethod
    def build_replace_pk_sql(
        self,
        schema: str,
        table_name: str,
        old_pks: List[str],
        new_pks: List[str],
        pk_raw_map: Dict[str, str],
    ) -> List[str]:
        """生成重建主键约束的 DDL 语句列表。"""

    @abstractmethod
    def build_table_comment_sql(
        self,
        schema: str,
        table_name: str,
        comment: str,
    ) -> str:
        """生成修改表注释的 DDL 语句。"""

    @abstractmethod
    def build_column_comment_sql(
        self,
        schema: str,
        table_name: str,
        target_col: ColumnMeta,
        comment: str,
    ) -> str:
        """生成修改字段注释的 DDL 语句。"""

    def build_create_unique_index_sql(
        self,
        schema: str,
        table_name: str,
        index: IndexMeta,
        col_raw_map: Dict[str, str],
    ) -> str:
        return self.build_create_index_sql(schema, table_name, index, col_raw_map)

    def build_create_index_sql(
        self,
        schema: str,
        table_name: str,
        index: IndexMeta,
        col_raw_map: Dict[str, str],
    ) -> str:
        cols = ", ".join(
            self.quote_ident(col_raw_map.get(c, c)) for c in index.columns
        )
        idx_name = self.quote_ident(index.index_name)
        tbl = self.qualify_table(schema, table_name)
        kind = "UNIQUE INDEX" if index.is_unique else "INDEX"
        return f"CREATE {kind} {idx_name} ON {tbl} ({cols});"

    @staticmethod
    def _format_default_clause(default_val: Optional[str]) -> str:
        if default_val is None or str(default_val).strip() == "":
            return ""
        val = str(default_val).strip()
        return f" DEFAULT {val}"


class MySQLDialect(BaseDialect):
    """MySQL 5.7 / 8.0+ 方言实现。"""

    db_type = "MYSQL"

    def quote_ident(self, identifier: str) -> str:
        escaped = identifier.replace("`", "``")
        return f"`{escaped}`"

    def placeholder(self, index: int) -> str:
        return "%s"

    def list_schemas_sql(self) -> str:
        return (
            "SELECT SCHEMA_NAME FROM information_schema.SCHEMATA "
            "WHERE SCHEMA_NAME NOT IN ('information_schema', 'mysql', 'performance_schema', 'sys') "
            "ORDER BY SCHEMA_NAME"
        )

    def list_tables_sql(self) -> str:
        return (
            "SELECT TABLE_NAME, TABLE_COMMENT FROM information_schema.TABLES "
            "WHERE TABLE_SCHEMA = %s AND TABLE_TYPE = 'BASE TABLE' "
            "ORDER BY TABLE_NAME"
        )

    def list_columns_sql(self) -> str:
        return (
            "SELECT COLUMN_NAME, DATA_TYPE, COLUMN_TYPE, CHARACTER_MAXIMUM_LENGTH, "
            "NUMERIC_PRECISION, NUMERIC_SCALE, IS_NULLABLE, COLUMN_DEFAULT, COLUMN_COMMENT "
            "FROM information_schema.COLUMNS "
            "WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s "
            "ORDER BY ORDINAL_POSITION"
        )

    def list_primary_keys_sql(self) -> str:
        return (
            "SELECT COLUMN_NAME FROM information_schema.KEY_COLUMN_USAGE "
            "WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s AND CONSTRAINT_NAME = 'PRIMARY' "
            "ORDER BY ORDINAL_POSITION"
        )

    def list_indexes_sql(self) -> str:
        return (
            "SELECT INDEX_NAME, NON_UNIQUE, COLUMN_NAME, SEQ_IN_INDEX "
            "FROM information_schema.STATISTICS "
            "WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s AND INDEX_NAME != 'PRIMARY' "
            "ORDER BY INDEX_NAME, SEQ_IN_INDEX"
        )

    def list_foreign_keys_sql(self) -> str:
        return (
            "SELECT TABLE_NAME, REFERENCED_TABLE_NAME "
            "FROM information_schema.KEY_COLUMN_USAGE "
            "WHERE TABLE_SCHEMA = %s AND REFERENCED_TABLE_NAME IS NOT NULL "
            "AND REFERENCED_TABLE_SCHEMA = TABLE_SCHEMA"
        )

    def normalize_type(
        self,
        raw_type: str,
        length: Optional[int] = None,
        precision: Optional[int] = None,
        scale: Optional[int] = None,
    ) -> str:
        t = (raw_type or "").upper()
        if t in ("VARCHAR", "CHAR", "TINYTEXT", "ENUM", "SET"):
            return "STRING"
        if t in ("TINYINT", "SMALLINT", "MEDIUMINT", "INT", "INTEGER", "BIGINT", "BIT"):
            return "INT"
        if t in ("DECIMAL", "NUMERIC", "FLOAT", "DOUBLE"):
            return "DECIMAL"
        if t in ("DATE", "DATETIME", "TIMESTAMP", "TIME", "YEAR"):
            return "DATETIME"
        if t in ("TEXT", "MEDIUMTEXT", "LONGTEXT", "JSON"):
            return "CLOB"
        if t in ("BLOB", "TINYBLOB", "MEDIUMBLOB", "LONGBLOB", "BINARY", "VARBINARY"):
            return "BLOB"
        return "STRING"

    def map_column_ddl_type(self, col: ColumnMeta) -> str:
        nt = col.norm_type
        if nt == "STRING":
            length = col.length or 255
            return f"VARCHAR({min(length, 16383)})"
        if nt == "INT":
            return "BIGINT"
        if nt == "DECIMAL":
            p = col.precision or 18
            s = col.scale if col.scale is not None else 2
            return f"DECIMAL({p},{s})"
        if nt == "DATETIME":
            return "DATETIME"
        if nt == "CLOB":
            return "LONGTEXT"
        if nt == "BLOB":
            return "LONGBLOB"
        return "VARCHAR(255)"

    def build_row_hash_sql(
        self,
        schema: str,
        table_name: str,
        pk_cols: List[ColumnMeta],
        hash_cols: List[ColumnMeta],
    ) -> str:
        pk_select = ", ".join(self.quote_ident(c.raw_name) for c in pk_cols)
        non_blob = [c for c in hash_cols if c.norm_type != "BLOB"]
        if not non_blob:
            non_blob = pk_cols
        coalesce_exprs = [
            f"IFNULL(CAST({self.quote_ident(c.raw_name)} AS CHAR), '__NULL__')"
            for c in non_blob
        ]
        concat_expr = ", ".join(coalesce_exprs)
        tbl = self.qualify_table(schema, table_name)
        return (
            f"SELECT {pk_select}, "
            f"UPPER(MD5(CONCAT_WS('#|#', {concat_expr}))) AS row_hash "
            f"FROM {tbl}"
        )

    def _col_def(self, col: ColumnMeta, include_nullability: bool = True) -> str:
        ddl_type = self.map_column_ddl_type(col)
        default_clause = self._format_default_clause(col.default_val)
        null_clause = ""
        if include_nullability:
            null_clause = " NULL" if col.nullable else " NOT NULL"
        comment_clause = ""
        if col.comment:
            esc = col.comment.replace("'", "''").replace("\\", "\\\\")
            comment_clause = f" COMMENT '{esc}'"
        return f"{self.quote_ident(col.raw_name)} {ddl_type}{default_clause}{null_clause}{comment_clause}"

    def build_create_table_sql(self, schema: str, table_meta: TableMeta) -> List[str]:
        tbl = self.qualify_table(schema, table_meta.table_name)
        col_lines = [f"  {self._col_def(col)}" for col in table_meta.columns.values()]
        if table_meta.primary_keys:
            pk_cols = ", ".join(
                self.quote_ident(table_meta.columns[k].raw_name if k in table_meta.columns else k)
                for k in table_meta.primary_keys
            )
            col_lines.append(f"  PRIMARY KEY ({pk_cols})")
        body = ",\n".join(col_lines)
        tbl_comment = ""
        if table_meta.comment:
            esc = table_meta.comment.replace("'", "''").replace("\\", "\\\\")
            tbl_comment = f" COMMENT='{esc}'"
        stmts = [f"CREATE TABLE {tbl} (\n{body}\n){tbl_comment};"]
        raw_map = {k: col.raw_name for k, col in table_meta.columns.items()}
        for index in table_meta.indexes:
            stmts.append(
                self.build_create_index_sql(schema, table_meta.table_name, index, raw_map)
            )
        return stmts

    def build_add_column_sql(self, schema: str, table_name: str, col: ColumnMeta) -> List[str]:
        tbl = self.qualify_table(schema, table_name)
        return [f"ALTER TABLE {tbl} ADD COLUMN {self._col_def(col)};"]

    def build_modify_column_sql(
        self,
        schema: str,
        table_name: str,
        target_col: ColumnMeta,
        source_col: ColumnMeta,
        include_nullability: bool,
    ) -> List[str]:
        tbl = self.qualify_table(schema, table_name)
        col_copy = ColumnMeta(
            norm_name=target_col.norm_name,
            raw_name=target_col.raw_name,
            norm_type=source_col.norm_type,
            raw_type=source_col.raw_type,
            length=source_col.length,
            precision=source_col.precision,
            scale=source_col.scale,
            nullable=source_col.nullable,
            default_val=source_col.default_val,
            comment=source_col.comment,
        )
        return [
            f"ALTER TABLE {tbl} MODIFY COLUMN {self._col_def(col_copy, include_nullability=True)};"
        ]

    def build_replace_pk_sql(
        self,
        schema: str,
        table_name: str,
        old_pks: List[str],
        new_pks: List[str],
        pk_raw_map: Dict[str, str],
    ) -> List[str]:
        tbl = self.qualify_table(schema, table_name)
        stmts: List[str] = []
        if old_pks:
            stmts.append(f"ALTER TABLE {tbl} DROP PRIMARY KEY;")
        if new_pks:
            cols = ", ".join(self.quote_ident(pk_raw_map.get(c, c)) for c in new_pks)
            stmts.append(f"ALTER TABLE {tbl} ADD PRIMARY KEY ({cols});")
        return stmts

    def build_table_comment_sql(
        self,
        schema: str,
        table_name: str,
        comment: str,
    ) -> str:
        esc = (comment or "").replace("'", "''").replace("\\", "\\\\")
        return f"ALTER TABLE {self.qualify_table(schema, table_name)} COMMENT='{esc}';"

    def build_column_comment_sql(
        self,
        schema: str,
        table_name: str,
        target_col: ColumnMeta,
        comment: str,
    ) -> str:
        # MySQL 没有独立的列注释语句，只能通过 MODIFY COLUMN 携带新注释。
        # 使用目标列当前的其他属性，避免只改注释时改变类型/NULL/默认值。
        col_copy = ColumnMeta(
            norm_name=target_col.norm_name,
            raw_name=target_col.raw_name,
            norm_type=target_col.norm_type,
            raw_type=target_col.raw_type,
            length=target_col.length,
            precision=target_col.precision,
            scale=target_col.scale,
            nullable=target_col.nullable,
            default_val=target_col.default_val,
            comment=comment,
        )
        return (
            f"ALTER TABLE {self.qualify_table(schema, table_name)} "
            f"MODIFY COLUMN {self._col_def(col_copy, include_nullability=True)};"
        )


class _OracleDamengSharedMixin(BaseDialect):
    """Oracle 与达梦 DM8 公共方言逻辑。"""

    def quote_ident(self, identifier: str) -> str:
        escaped = identifier.replace('"', '""')
        return f'"{escaped}"'

    def placeholder(self, index: int) -> str:
        return f":{index}"

    def list_tables_sql(self) -> str:
        return (
            "SELECT t.TABLE_NAME, c.COMMENTS "
            "FROM ALL_TABLES t "
            "LEFT JOIN ALL_TAB_COMMENTS c "
            "ON t.OWNER = c.OWNER AND t.TABLE_NAME = c.TABLE_NAME "
            "WHERE t.OWNER = :1 "
            "ORDER BY t.TABLE_NAME"
        )

    def list_columns_sql(self) -> str:
        return (
            "SELECT col.COLUMN_NAME, col.DATA_TYPE, col.CHAR_LENGTH, col.DATA_LENGTH, "
            "col.DATA_PRECISION, col.DATA_SCALE, col.NULLABLE, col.DATA_DEFAULT, com.COMMENTS "
            "FROM ALL_TAB_COLUMNS col "
            "LEFT JOIN ALL_COL_COMMENTS com "
            "ON col.OWNER = com.OWNER AND col.TABLE_NAME = com.TABLE_NAME "
            "AND col.COLUMN_NAME = com.COLUMN_NAME "
            "WHERE col.OWNER = :1 AND col.TABLE_NAME = :2 "
            "ORDER BY col.COLUMN_ID"
        )

    def list_primary_keys_sql(self) -> str:
        return (
            "SELECT cc.COLUMN_NAME "
            "FROM ALL_CONSTRAINTS con "
            "JOIN ALL_CONS_COLUMNS cc "
            "ON con.OWNER = cc.OWNER AND con.CONSTRAINT_NAME = cc.CONSTRAINT_NAME "
            "WHERE con.OWNER = :1 AND con.TABLE_NAME = :2 "
            "AND con.CONSTRAINT_TYPE = 'P' "
            "ORDER BY cc.POSITION"
        )

    def list_indexes_sql(self) -> str:
        return (
            "SELECT idx.INDEX_NAME, idx.UNIQUENESS, ic.COLUMN_NAME, ic.COLUMN_POSITION "
            "FROM ALL_INDEXES idx "
            "JOIN ALL_IND_COLUMNS ic "
            "ON idx.OWNER = ic.INDEX_OWNER AND idx.INDEX_NAME = ic.INDEX_NAME "
            "WHERE idx.TABLE_OWNER = :1 AND idx.TABLE_NAME = :2 "
            # 用约束的 INDEX_NAME 排除主键索引。达梦中 PK 约束名与底层索引名
            # 可能不同（如 CONS... / INDEX...），只比较 CONSTRAINT_NAME 会漏排除。
            "AND NOT EXISTS ("
            "  SELECT 1 FROM ALL_CONSTRAINTS con "
            "  WHERE con.OWNER = :3 AND con.TABLE_NAME = :4 "
            "  AND con.CONSTRAINT_TYPE = 'P' AND con.INDEX_NAME = idx.INDEX_NAME"
            ") "
            "ORDER BY idx.INDEX_NAME, ic.COLUMN_POSITION"
        )

    def list_foreign_keys_sql(self) -> str:
        return (
            "SELECT c.TABLE_NAME, p.TABLE_NAME "
            "FROM ALL_CONSTRAINTS c "
            "JOIN ALL_CONSTRAINTS p "
            "ON c.R_OWNER = p.OWNER AND c.R_CONSTRAINT_NAME = p.CONSTRAINT_NAME "
            "WHERE c.OWNER = :1 AND c.CONSTRAINT_TYPE = 'R' "
            "AND p.OWNER = :1"
        )

    def _col_def(self, col: ColumnMeta, include_nullability: bool = True) -> str:
        ddl_type = self.map_column_ddl_type(col)
        default_clause = self._format_default_clause(col.default_val)
        null_clause = ""
        if include_nullability:
            null_clause = " NULL" if col.nullable else " NOT NULL"
        return f"{self.quote_ident(col.raw_name)} {ddl_type}{default_clause}{null_clause}"

    def build_create_table_sql(self, schema: str, table_meta: TableMeta) -> List[str]:
        tbl = self.qualify_table(schema, table_meta.table_name)
        col_lines = [f"  {self._col_def(col)}" for col in table_meta.columns.values()]
        if table_meta.primary_keys:
            pk_cols = ", ".join(
                self.quote_ident(table_meta.columns[k].raw_name if k in table_meta.columns else k)
                for k in table_meta.primary_keys
            )
            col_lines.append(f"  CONSTRAINT {self.quote_ident('PK_' + table_meta.table_name[:25])} PRIMARY KEY ({pk_cols})")
        body = ",\n".join(col_lines)
        stmts = [f"CREATE TABLE {tbl} (\n{body}\n);"]

        if table_meta.comment:
            esc = table_meta.comment.replace("'", "''")
            stmts.append(f"COMMENT ON TABLE {tbl} IS '{esc}';")
        for col in table_meta.columns.values():
            if col.comment:
                esc = col.comment.replace("'", "''")
                stmts.append(
                    f"COMMENT ON COLUMN {tbl}.{self.quote_ident(col.raw_name)} IS '{esc}';"
                )
        raw_map = {k: col.raw_name for k, col in table_meta.columns.items()}
        for index in table_meta.indexes:
            stmts.append(
                self.build_create_index_sql(schema, table_meta.table_name, index, raw_map)
            )
        return stmts

    def build_add_column_sql(self, schema: str, table_name: str, col: ColumnMeta) -> List[str]:
        tbl = self.qualify_table(schema, table_name)
        stmts = [f"ALTER TABLE {tbl} ADD ({self._col_def(col)});"]
        if col.comment:
            esc = col.comment.replace("'", "''")
            stmts.append(
                f"COMMENT ON COLUMN {tbl}.{self.quote_ident(col.raw_name)} IS '{esc}';"
            )
        return stmts

    def build_modify_column_sql(
        self,
        schema: str,
        table_name: str,
        target_col: ColumnMeta,
        source_col: ColumnMeta,
        include_nullability: bool,
    ) -> List[str]:
        tbl = self.qualify_table(schema, table_name)
        col_copy = ColumnMeta(
            norm_name=target_col.norm_name,
            raw_name=target_col.raw_name,
            norm_type=source_col.norm_type,
            raw_type=source_col.raw_type,
            length=source_col.length,
            precision=source_col.precision,
            scale=source_col.scale,
            nullable=source_col.nullable,
            default_val=source_col.default_val,
            comment=source_col.comment,
        )
        # Oracle/达梦中仅在 nullable 状态确实翻转时输出 NULL/NOT NULL，防止 ORA-01442
        return [
            f"ALTER TABLE {tbl} MODIFY ({self._col_def(col_copy, include_nullability=include_nullability)});"
        ]

    def _build_index_sql(
        self,
        schema: str,
        table_name: str,
        index: IndexMeta,
        col_raw_map: Dict[str, str],
    ) -> str:
        cols = ", ".join(
            self.quote_ident(col_raw_map.get(c, c)) for c in index.columns
        )
        idx_name = self.quote_ident(index.index_name)
        if schema:
            # Oracle/达梦索引属于 Schema 对象；显式限定到目标 Schema，
            # 避免同名的源 Schema 索引与备份/目标 Schema 索引冲突。
            idx_name = f"{self.quote_ident(schema)}.{idx_name}"
        kind = "UNIQUE INDEX" if index.is_unique else "INDEX"
        tbl = self.qualify_table(schema, table_name)
        return f"CREATE {kind} {idx_name} ON {tbl} ({cols});"

    def build_create_index_sql(
        self,
        schema: str,
        table_name: str,
        index: IndexMeta,
        col_raw_map: Dict[str, str],
    ) -> str:
        return self._build_index_sql(schema, table_name, index, col_raw_map)

    def build_create_unique_index_sql(
        self,
        schema: str,
        table_name: str,
        index: IndexMeta,
        col_raw_map: Dict[str, str],
    ) -> str:
        return self._build_index_sql(schema, table_name, index, col_raw_map)

    def build_table_comment_sql(
        self,
        schema: str,
        table_name: str,
        comment: str,
    ) -> str:
        esc = (comment or "").replace("'", "''")
        return f"COMMENT ON TABLE {self.qualify_table(schema, table_name)} IS '{esc}';"

    def build_column_comment_sql(
        self,
        schema: str,
        table_name: str,
        target_col: ColumnMeta,
        comment: str,
    ) -> str:
        esc = (comment or "").replace("'", "''")
        return (
            f"COMMENT ON COLUMN {self.qualify_table(schema, table_name)}."
            f"{self.quote_ident(target_col.raw_name)} IS '{esc}';"
        )

    def build_replace_pk_sql(
        self,
        schema: str,
        table_name: str,
        old_pks: List[str],
        new_pks: List[str],
        pk_raw_map: Dict[str, str],
    ) -> List[str]:
        tbl = self.qualify_table(schema, table_name)
        stmts: List[str] = []
        if old_pks:
            stmts.append(f"ALTER TABLE {tbl} DROP PRIMARY KEY;")
        if new_pks:
            cols = ", ".join(self.quote_ident(pk_raw_map.get(c, c)) for c in new_pks)
            pk_name = self.quote_ident(f"PK_{table_name[:25]}")
            stmts.append(f"ALTER TABLE {tbl} ADD CONSTRAINT {pk_name} PRIMARY KEY ({cols});")
        return stmts


class OracleDialect(_OracleDamengSharedMixin):
    """Oracle 方言实现。

    - 12.1+ 默认使用 Thin 模式；
    - 11gR2 需要 Thick 模式（Oracle Instant Client 19+），数据库端 Row-Hash
      使用的 ``STANDARD_HASH`` 在 11g 不可用，引擎会自动回退到 Python 规范化签名。
    """

    db_type = "ORACLE"

    def list_schemas_sql(self) -> str:
        return "SELECT USERNAME FROM ALL_USERS WHERE ORACLE_MAINTAINED = 'N' ORDER BY USERNAME"

    def list_schemas_fallback_sql(self) -> Optional[str]:
        return "SELECT USERNAME FROM ALL_USERS ORDER BY USERNAME"

    def normalize_type(
        self,
        raw_type: str,
        length: Optional[int] = None,
        precision: Optional[int] = None,
        scale: Optional[int] = None,
    ) -> str:
        t = (raw_type or "").upper()
        if t in ("VARCHAR2", "VARCHAR", "CHAR", "NVARCHAR2", "NCHAR"):
            return "STRING"
        if t in ("INTEGER", "INT", "SMALLINT"):
            return "INT"
        if t == "NUMBER":
            if scale is not None and scale == 0:
                return "INT"
            return "DECIMAL"
        if t in ("FLOAT", "BINARY_FLOAT", "BINARY_DOUBLE"):
            return "DECIMAL"
        if t.startswith("TIMESTAMP") or t == "DATE":
            return "DATETIME"
        if t in ("CLOB", "NCLOB", "LONG"):
            return "CLOB"
        if t in ("BLOB", "RAW", "LONG RAW", "BFILE"):
            return "BLOB"
        return "STRING"

    def map_column_ddl_type(self, col: ColumnMeta) -> str:
        nt = col.norm_type
        if nt == "STRING":
            length = col.length or 255
            return f"VARCHAR2({min(length, 4000)})"
        if nt == "INT":
            return "NUMBER(19,0)"
        if nt == "DECIMAL":
            p = col.precision or 18
            s = col.scale if col.scale is not None else 2
            return f"NUMBER({p},{s})"
        if nt == "DATETIME":
            return "TIMESTAMP"
        if nt == "CLOB":
            return "CLOB"
        if nt == "BLOB":
            return "BLOB"
        return "VARCHAR2(255)"

    def build_row_hash_sql(
        self,
        schema: str,
        table_name: str,
        pk_cols: List[ColumnMeta],
        hash_cols: List[ColumnMeta],
    ) -> str:
        pk_select = ", ".join(self.quote_ident(c.raw_name) for c in pk_cols)
        non_blob = [c for c in hash_cols if c.norm_type != "BLOB"]
        if not non_blob:
            non_blob = pk_cols
        parts = []
        for c in non_blob:
            q = self.quote_ident(c.raw_name)
            if c.norm_type == "CLOB":
                parts.append(f"NVL(DBMS_LOB.SUBSTR({q}, 4000, 1), '__NULL__')")
            else:
                parts.append(f"NVL(TO_CHAR({q}), '__NULL__')")
        concat_expr = " || '#|#' || ".join(parts)
        tbl = self.qualify_table(schema, table_name)
        return (
            f"SELECT {pk_select}, "
            f"RAWTOHEX(STANDARD_HASH({concat_expr}, 'MD5')) AS row_hash "
            f"FROM {tbl}"
        )


class DamengDialect(_OracleDamengSharedMixin):
    """达梦 DM8 方言实现。"""

    db_type = "DAMENG"

    def list_schemas_sql(self) -> str:
        return "SELECT NAME FROM SYSOBJECTS WHERE TYPE$ = 'SCH' ORDER BY NAME"

    def list_columns_sql(self) -> str:
        # 达梦 ALL_COL_COMMENTS.OWNER 是“用户”而不是“Schema”：
        # 通过 CREATE SCHEMA ... AUTHORIZATION 创建的备份 Schema 中，
        # OWNER 仍指向原用户，必须用 SCHEMA_NAME 关联才能读到列注释。
        return (
            "SELECT col.COLUMN_NAME, col.DATA_TYPE, col.CHAR_LENGTH, col.DATA_LENGTH, "
            "col.DATA_PRECISION, col.DATA_SCALE, col.NULLABLE, col.DATA_DEFAULT, com.COMMENTS "
            "FROM ALL_TAB_COLUMNS col "
            "LEFT JOIN ALL_COL_COMMENTS com "
            "ON com.SCHEMA_NAME = col.OWNER AND com.TABLE_NAME = col.TABLE_NAME "
            "AND com.COLUMN_NAME = col.COLUMN_NAME "
            "WHERE col.OWNER = :1 AND col.TABLE_NAME = :2 "
            "ORDER BY col.COLUMN_ID"
        )

    def normalize_type(
        self,
        raw_type: str,
        length: Optional[int] = None,
        precision: Optional[int] = None,
        scale: Optional[int] = None,
    ) -> str:
        t = (raw_type or "").upper()
        if t in ("VARCHAR", "VARCHAR2", "CHAR", "CHARACTER", "NVARCHAR", "NVARCHAR2"):
            return "STRING"
        if t in ("TINYINT", "SMALLINT", "INT", "INTEGER", "BIGINT", "BIT"):
            return "INT"
        if t in ("DECIMAL", "DEC", "NUMERIC", "NUMBER", "FLOAT", "DOUBLE", "REAL"):
            if t == "NUMBER" and scale is not None and scale == 0:
                return "INT"
            return "DECIMAL"
        if t.startswith("TIMESTAMP") or t in ("DATE", "DATETIME", "TIME"):
            return "DATETIME"
        if t in ("CLOB", "TEXT", "LONGVARCHAR"):
            return "CLOB"
        if t in ("BLOB", "IMAGE", "BINARY", "VARBINARY", "LONGVARBINARY"):
            return "BLOB"
        return "STRING"

    def map_column_ddl_type(self, col: ColumnMeta) -> str:
        nt = col.norm_type
        if nt == "STRING":
            length = col.length or 255
            return f"VARCHAR2({min(length, 8188)})"
        if nt == "INT":
            return "BIGINT"
        if nt == "DECIMAL":
            p = col.precision or 18
            s = col.scale if col.scale is not None else 2
            return f"NUMBER({p},{s})"
        if nt == "DATETIME":
            return "TIMESTAMP"
        if nt == "CLOB":
            return "CLOB"
        if nt == "BLOB":
            return "BLOB"
        return "VARCHAR2(255)"

    def build_row_hash_sql(
        self,
        schema: str,
        table_name: str,
        pk_cols: List[ColumnMeta],
        hash_cols: List[ColumnMeta],
    ) -> str:
        pk_select = ", ".join(self.quote_ident(c.raw_name) for c in pk_cols)
        non_blob = [c for c in hash_cols if c.norm_type != "BLOB"]
        if not non_blob:
            non_blob = pk_cols
        parts = []
        for c in non_blob:
            q = self.quote_ident(c.raw_name)
            if c.norm_type == "CLOB":
                parts.append(f"NVL(DBMS_LOB.SUBSTR({q}, 4000, 1), '__NULL__')")
            else:
                parts.append(f"NVL(TO_CHAR({q}), '__NULL__')")
        concat_expr = " || '#|#' || ".join(parts)
        tbl = self.qualify_table(schema, table_name)
        return (
            f"SELECT {pk_select}, "
            f"UPPER(MD5({concat_expr})) AS row_hash "
            f"FROM {tbl}"
        )


def get_dialect(db_type: str) -> BaseDialect:
    key = (db_type or "").upper().strip()
    if key == "MYSQL":
        return MySQLDialect()
    if key == "ORACLE":
        return OracleDialect()
    if key in ("DAMENG", "DM", "DM8"):
        return DamengDialect()
    raise ValueError(f"不支持的数据库类型: {db_type}")
