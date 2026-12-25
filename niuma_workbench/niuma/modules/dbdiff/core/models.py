"""核心领域模型与异常定义。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple


@dataclass
class DataSourceConfig:
    id: Optional[int]
    conn_name: str
    db_type: str          # 'ORACLE' | 'DAMENG' | 'MYSQL'
    host: str
    port: int
    db_or_service: str    # Oracle 为 ServiceName/SID，达梦/MySQL 为库名
    username: str
    password: str         # 运行时解密后的明文密码
    default_schema: str = ""  # 可选默认 Schema（用于自动注册的备份库）


@dataclass
class ColumnMeta:
    norm_name: str               # 大写标准化列名（用于跨库比对 Key）
    raw_name: str                # 原始列名（用于生成同库 SQL）
    norm_type: str               # 'STRING' | 'INT' | 'DECIMAL' | 'DATETIME' | 'CLOB' | 'BLOB'
    raw_type: str                # 数据库原生类型名（如 VARCHAR2, NUMBER, BIGINT）
    length: Optional[int] = None
    precision: Optional[int] = None
    scale: Optional[int] = None
    nullable: bool = True
    default_val: Optional[str] = None
    comment: Optional[str] = None


@dataclass
class IndexMeta:
    index_name: str
    is_unique: bool
    columns: List[str]           # 大写标准化列名列表（按索引顺序）


@dataclass
class TableMeta:
    schema: str
    table_name: str
    comment: Optional[str] = None
    primary_keys: List[str] = field(default_factory=list)   # 大写标准化主键列名列表
    columns: Dict[str, ColumnMeta] = field(default_factory=dict)
    indexes: List[IndexMeta] = field(default_factory=list)


@dataclass
class BackupVersionRecord:
    id: Optional[int]
    version_tag: str
    remark: str
    datasource_id: int
    schema_name: str
    source_table: str
    backup_table: str
    row_count: int = 0
    created_at: str = ""


@dataclass
class BackupVersionSummary:
    datasource_id: int
    schema_name: str
    version_tag: str
    remark: str
    table_count: int
    created_at: str


@dataclass
class BackupTableConfigSummary:
    """一份命名的备份表配置，可跨多个数据源/Schema 选择表。"""

    id: int
    config_name: str
    remark: str
    table_count: int
    datasource_count: int
    created_at: str
    updated_at: str


@dataclass
class BackupConfigItem:
    """跨库配置中的一张表。"""

    datasource_id: int
    schema_name: str
    table_name: str
    datasource_name: str = ""


@dataclass
class DataDiffResult:
    table_name: str
    table_comment: str = ""
    old_row_count: int = 0
    new_row_count: int = 0
    insert_count: int = 0
    update_count: int = 0
    delete_count: int = 0
    skipped_count: int = 0
    chunked_count: int = 0
    insert_sqls: List[str] = field(default_factory=list)
    update_sqls: List[str] = field(default_factory=list)
    delete_sqls: List[str] = field(default_factory=list)
    used_pks: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    error_message: Optional[str] = None

    @property
    def has_changes(self) -> bool:
        return (
            self.insert_count
            + self.update_count
            + self.delete_count
            + self.skipped_count
        ) > 0

    def all_dml_sqls(self) -> List[str]:
        return self.insert_sqls + self.update_sqls + self.delete_sqls


@dataclass
class TableSchemaDiff:
    table_name: str
    diff_category: str           # 'ONLY_SOURCE' | 'ONLY_TARGET' | 'MODIFIED' | 'SAME'
    table_comment: str = ""
    detail_messages: List[str] = field(default_factory=list)
    create_sqls: List[str] = field(default_factory=list)
    alter_sqls: List[str] = field(default_factory=list)
    drop_sqls: List[str] = field(default_factory=list)
    data_diff: Optional[DataDiffResult] = None

    @property
    def has_ddl_changes(self) -> bool:
        return bool(self.create_sqls or self.alter_sqls or self.drop_sqls)

    @property
    def has_dml_changes(self) -> bool:
        return bool(self.data_diff and self.data_diff.has_changes)

    def render_table_sql(self, include_dangerous_drops: bool = False) -> str:
        lines: List[str] = []
        if self.data_diff:
            for warning in self.data_diff.warnings:
                lines.append(f"-- 警告: {warning}")
            if self.data_diff.chunked_count:
                lines.append(
                    f"-- 提示: {self.data_diff.chunked_count} 行大 BLOB "
                    "使用 PL/SQL 分块导出（DBMS_LOB.WRITEAPPEND）"
                )
                lines.append(
                    "-- 说明: 若提示 DBMS_LOB 包不存在，请由 DBA 执行 "
                    "SP_CREATE_SYSTEM_PACKAGES(1,'DBMS_LOB');"
                )
                lines.append(
                    "-- 说明: 本段包含 PL/SQL 匿名块，请使用支持 END; / 的"
                    "工具执行。"
                )
        lines.extend(self.create_sqls)
        lines.extend(self.alter_sqls)
        if self.data_diff and self.data_diff.has_changes:
            lines.extend(self.data_diff.all_dml_sqls())
        for stmt in self.drop_sqls:
            if include_dangerous_drops and stmt.startswith("-- "):
                lines.append(stmt[3:])
            else:
                lines.append(stmt)
        return "\n".join(lines)


@dataclass
class SchemaDiffResult:
    source_schema: str
    target_schema: str
    table_diffs: List[TableSchemaDiff] = field(default_factory=list)

    @property
    def changed_tables(self) -> List[TableSchemaDiff]:
        return [
            t for t in self.table_diffs
            if t.has_ddl_changes or t.has_dml_changes
        ]

    def build_full_sync_script(
        self,
        include_dangerous_drops: bool = False,
        foreign_keys: Optional[List[Tuple[str, str]]] = None,
        include_commit: bool = True,
    ) -> str:
        """按标准执行顺序组装完整同步脚本：
        1. CREATE TABLE
        2. ALTER TABLE ADD / MODIFY
        3. INSERT / UPDATE / DELETE
        4. DROP COLUMN / DROP TABLE
        5. COMMIT;（``include_commit=False`` 时不输出）

        传入 ``foreign_keys`` 时，第 3 段按外键依赖排序：
        INSERT/UPDATE 父表优先，DELETE 子表优先。
        """
        creates: List[str] = []
        alters: List[str] = []
        dmls: List[str] = []
        drops: List[str] = []

        for td in self.table_diffs:
            if td.create_sqls:
                creates.append(f"-- [新建表] {td.table_name}")
                creates.extend(td.create_sqls)
            if td.alter_sqls:
                alters.append(f"-- [结构变更] {td.table_name}")
                alters.extend(td.alter_sqls)
            if td.drop_sqls:
                drops.append(f"-- [高危清理] {td.table_name}")
                for stmt in td.drop_sqls:
                    if include_dangerous_drops and stmt.startswith("-- "):
                        drops.append(stmt[3:])
                    else:
                        drops.append(stmt)

        if foreign_keys is None:
            for td in self.table_diffs:
                if td.data_diff and td.data_diff.has_changes:
                    if td.data_diff.warnings:
                        dmls.extend(f"-- 警告: {w}" for w in td.data_diff.warnings)
                    if td.data_diff.chunked_count:
                        dmls.append(
                            f"-- 提示: {td.data_diff.chunked_count} 行大 BLOB "
                            "使用 PL/SQL 分块导出"
                        )
                    dmls.append(
                        f"-- [增量数据] {td.table_name} "
                        f"(+{td.data_diff.insert_count} ~{td.data_diff.update_count} -{td.data_diff.delete_count})"
                    )
                    dmls.extend(td.data_diff.all_dml_sqls())
        else:
            from niuma.modules.dbdiff.core.export_builder import (
                build_fk_ordered_dml_script,
                order_tables_by_foreign_keys,
            )

            data_results = {
                td.table_name: td.data_diff
                for td in self.table_diffs
                if td.data_diff and td.data_diff.has_changes
            }
            if data_results:
                ordered = order_tables_by_foreign_keys(
                    list(data_results.keys()), foreign_keys
                )
                dml_block = build_fk_ordered_dml_script(
                    data_results,
                    ordered,
                    include_commit=False,
                )
                if dml_block.strip():
                    dmls.append(dml_block)

        if any(
            td.data_diff and td.data_diff.chunked_count
            for td in self.table_diffs
        ):
            dmls.insert(
                0,
                "-- 说明: 大 BLOB 分块写入依赖 DBMS_LOB 系统包；若提示包不存在，"
                "请由 DBA 执行 SP_CREATE_SYSTEM_PACKAGES(1,'DBMS_LOB');",
            )
            dmls.insert(
                1,
                "-- 说明: 本段包含 PL/SQL 匿名块，请使用支持 END; / 的"
                "工具执行。",
            )

        sections: List[str] = []
        for title, block in [
            ("-- ================= 1. CREATE TABLE =================", creates),
            ("-- ================= 2. ALTER TABLE ==================", alters),
            ("-- ================= 3. DATA DML =====================", dmls),
            ("-- ================= 4. DROP CLEANUP =================", drops),
        ]:
            if block:
                sections.append(title)
                sections.extend(block)
                sections.append("")

        if sections and include_commit:
            sections.append("COMMIT;")
        return "\n".join(sections)


class MissingPrimaryKeyException(Exception):
    """当待对比表缺少物理主键且未指定临时联合主键时抛出。"""

    def __init__(self, table_name: str, columns: List[str]) -> None:
        self.table_name = table_name
        self.columns = columns
        super().__init__(f"表 {table_name} 缺少物理主键，需要用户指定临时联合唯一键。")
