"""本地 SQLite 元数据存储管理（数据源配置、版本快照映射）。"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Dict, Iterator, List, Optional

from niuma.modules.dbdiff.config.crypto_util import CryptoUtil, get_app_data_dir, get_crypto_util
from niuma.modules.dbdiff.core.models import (
    BackupConfigItem,
    BackupTableConfigSummary,
    BackupVersionRecord,
    BackupVersionSummary,
    DataSourceConfig,
)


DB_FILE_NAME = "app_meta.db"


class LocalStore:
    """本地 SQLite 存储管理器。"""

    def __init__(
        self,
        db_path: Optional[Path] = None,
        crypto: Optional[CryptoUtil] = None,
    ) -> None:
        self.db_path = db_path or (get_app_data_dir() / DB_FILE_NAME)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.crypto = crypto or get_crypto_util()
        self._init_schema()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS t_datasource (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    conn_name TEXT NOT NULL UNIQUE,
                    db_type TEXT NOT NULL,
                    host TEXT NOT NULL,
                    port INTEGER NOT NULL,
                    db_or_service TEXT NOT NULL,
                    username TEXT NOT NULL,
                    password_enc TEXT NOT NULL,
                    default_schema TEXT DEFAULT '',
                    created_at TEXT NOT NULL
                )
                """
            )
            # 兼容已存在的旧版 app_meta.db 自动迁移字段
            cols = {
                r["name"]
                for r in conn.execute("PRAGMA table_info(t_datasource)").fetchall()
            }
            if "default_schema" not in cols:
                conn.execute(
                    "ALTER TABLE t_datasource ADD COLUMN default_schema TEXT DEFAULT ''"
                )

            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS t_backup_version (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    version_tag TEXT NOT NULL,
                    remark TEXT,
                    datasource_id INTEGER NOT NULL,
                    schema_name TEXT NOT NULL,
                    source_table TEXT NOT NULL,
                    backup_table TEXT NOT NULL,
                    row_count INTEGER DEFAULT 0,
                    created_at TEXT NOT NULL,
                    UNIQUE(datasource_id, schema_name, version_tag, source_table)
                )
                """
            )

            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS t_backup_table_config (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    datasource_id INTEGER NOT NULL,
                    schema_name TEXT NOT NULL,
                    table_name TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(datasource_id, schema_name, table_name)
                )
                """
            )

            self._migrate_backup_configs(conn)

    # ------------------------------------------------------------------
    # 跨库备份表配置表结构与历史迁移
    # ------------------------------------------------------------------
    @staticmethod
    def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
        return conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
            (table_name,),
        ).fetchone() is not None

    @staticmethod
    def _table_columns(conn: sqlite3.Connection, table_name: str) -> set:
        if not LocalStore._table_exists(conn, table_name):
            return set()
        return {
            r["name"]
            for r in conn.execute(
                f"PRAGMA table_info({table_name})"
            ).fetchall()
        }

    @staticmethod
    def _unique_config_name(
        conn: sqlite3.Connection,
        desired: str,
        schema_name: str,
        datasource_id: int,
    ) -> str:
        base = (desired or "").strip() or "配置"
        candidates = [
            base,
            f"{base}（{schema_name}）",
            f"{base}（{schema_name}-{datasource_id}）",
        ]
        for candidate in candidates:
            exists = conn.execute(
                "SELECT 1 FROM t_backup_config_global "
                "WHERE config_name = ? LIMIT 1",
                (candidate,),
            ).fetchone()
            if not exists:
                return candidate
        index = 2
        while True:
            candidate = f"{base}（{schema_name}-{datasource_id}-{index}）"
            exists = conn.execute(
                "SELECT 1 FROM t_backup_config_global "
                "WHERE config_name = ? LIMIT 1",
                (candidate,),
            ).fetchone()
            if not exists:
                return candidate
            index += 1

    def _migrate_backup_configs(self, conn: sqlite3.Connection) -> None:
        """建立跨库配置表，并迁移 v1.1.0 / v1.2.0 的旧配置。"""
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS t_backup_config_global (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                config_name TEXT NOT NULL UNIQUE,
                remark TEXT DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS t_backup_config_item (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                config_id INTEGER NOT NULL,
                datasource_id INTEGER NOT NULL,
                schema_name TEXT NOT NULL,
                table_name TEXT NOT NULL,
                UNIQUE(config_id, datasource_id, schema_name, table_name)
            )
            """
        )

        # v1.2.0：每个数据源/Schema 一份的 t_backup_config 结构
        if "datasource_id" in self._table_columns(conn, "t_backup_config"):
            rows = conn.execute(
                "SELECT id, datasource_id, schema_name, config_name, remark, "
                "created_at, updated_at FROM t_backup_config ORDER BY id"
            ).fetchall()
            for row in rows:
                name = self._unique_config_name(
                    conn,
                    str(row["config_name"]),
                    str(row["schema_name"]),
                    int(row["datasource_id"]),
                )
                cursor = conn.execute(
                    "INSERT INTO t_backup_config_global "
                    "(config_name, remark, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?)",
                    (
                        name,
                        str(row["remark"] or ""),
                        str(row["created_at"]),
                        str(row["updated_at"]),
                    ),
                )
                config_id = int(cursor.lastrowid)
                if self._table_exists(conn, "t_backup_config_table"):
                    items = conn.execute(
                        "SELECT table_name FROM t_backup_config_table "
                        "WHERE config_id = ?",
                        (row["id"],),
                    ).fetchall()
                    for item in items:
                        conn.execute(
                            "INSERT OR IGNORE INTO t_backup_config_item "
                            "(config_id, datasource_id, schema_name, table_name) "
                            "VALUES (?, ?, ?, ?)",
                            (
                                config_id,
                                int(row["datasource_id"]),
                                str(row["schema_name"]),
                                str(item["table_name"]),
                            ),
                        )
            conn.execute("DROP TABLE IF EXISTS t_backup_config_table")
            conn.execute("DROP TABLE IF EXISTS t_backup_config")

        # v1.1.0：t_backup_table_config 中每个库一份的单一配置
        legacy_rows = conn.execute(
            "SELECT datasource_id, schema_name, table_name "
            "FROM t_backup_table_config "
            "ORDER BY datasource_id, schema_name, table_name"
        ).fetchall()
        if legacy_rows:
            grouped: Dict[tuple, List[str]] = {}
            for row in legacy_rows:
                key = (int(row["datasource_id"]), str(row["schema_name"]))
                grouped.setdefault(key, []).append(str(row["table_name"]))
            now = self._now_str()
            for (datasource_id, schema_name), tables in grouped.items():
                name = self._unique_config_name(
                    conn, "默认配置", schema_name, datasource_id
                )
                cursor = conn.execute(
                    "INSERT INTO t_backup_config_global "
                    "(config_name, remark, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?)",
                    (name, "由旧版单一配置自动迁移", now, now),
                )
                config_id = int(cursor.lastrowid)
                for table_name in tables:
                    conn.execute(
                        "INSERT OR IGNORE INTO t_backup_config_item "
                        "(config_id, datasource_id, schema_name, table_name) "
                        "VALUES (?, ?, ?, ?)",
                        (config_id, datasource_id, schema_name, table_name),
                    )
            conn.execute("DELETE FROM t_backup_table_config")

    @staticmethod
    def _now_str() -> str:
        return datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    # ------------------------------------------------------------------
    # 数据源配置 CRUD
    # ------------------------------------------------------------------
    def _row_to_ds(self, row: sqlite3.Row) -> DataSourceConfig:
        return DataSourceConfig(
            id=row["id"],
            conn_name=row["conn_name"],
            db_type=row["db_type"],
            host=row["host"],
            port=row["port"],
            db_or_service=row["db_or_service"],
            username=row["username"],
            password=self.crypto.decrypt(row["password_enc"]),
            default_schema=row["default_schema"] or "",
        )

    def list_datasources(self) -> List[DataSourceConfig]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM t_datasource ORDER BY id ASC"
            ).fetchall()
        return [self._row_to_ds(row) for row in rows]

    def get_datasource(self, ds_id: int) -> Optional[DataSourceConfig]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM t_datasource WHERE id = ?", (ds_id,)
            ).fetchone()
        return self._row_to_ds(row) if row else None

    def get_datasource_by_name(self, conn_name: str) -> Optional[DataSourceConfig]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM t_datasource WHERE conn_name = ?", (conn_name.strip(),)
            ).fetchone()
        return self._row_to_ds(row) if row else None

    def save_datasource(self, ds: DataSourceConfig) -> int:
        """新增或更新数据源配置，返回记录 ID。"""
        password_enc = self.crypto.encrypt(ds.password)
        with self._connect() as conn:
            if ds.id is None:
                cursor = conn.execute(
                    """
                    INSERT INTO t_datasource (
                        conn_name, db_type, host, port, db_or_service,
                        username, password_enc, default_schema, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        ds.conn_name.strip(),
                        ds.db_type.upper(),
                        ds.host.strip(),
                        int(ds.port),
                        ds.db_or_service.strip(),
                        ds.username.strip(),
                        password_enc,
                        (ds.default_schema or "").strip(),
                        self._now_str(),
                    ),
                )
                ds.id = int(cursor.lastrowid)
                return ds.id
            else:
                conn.execute(
                    """
                    UPDATE t_datasource
                    SET conn_name = ?, db_type = ?, host = ?, port = ?,
                        db_or_service = ?, username = ?, password_enc = ?,
                        default_schema = ?
                    WHERE id = ?
                    """,
                    (
                        ds.conn_name.strip(),
                        ds.db_type.upper(),
                        ds.host.strip(),
                        int(ds.port),
                        ds.db_or_service.strip(),
                        ds.username.strip(),
                        password_enc,
                        (ds.default_schema or "").strip(),
                        ds.id,
                    ),
                )
                return ds.id

    def delete_datasource(self, ds_id: int) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM t_datasource WHERE id = ?", (ds_id,))
            conn.execute(
                "DELETE FROM t_backup_table_config WHERE datasource_id = ?",
                (ds_id,),
            )
            conn.execute(
                "DELETE FROM t_backup_config_item WHERE datasource_id = ?",
                (ds_id,),
            )
            # 删除该库的表后，跨库配置若已为空，一并清理
            conn.execute(
                "DELETE FROM t_backup_config_global WHERE id NOT IN "
                "(SELECT DISTINCT config_id FROM t_backup_config_item)"
            )

    # ------------------------------------------------------------------
    # 跨库备份表配置 CRUD
    # ------------------------------------------------------------------
    @staticmethod
    def _normalize_config_items(
        items: List[BackupConfigItem],
    ) -> Dict[tuple, BackupConfigItem]:
        unique: Dict[tuple, BackupConfigItem] = {}
        for item in items:
            table_name = (item.table_name or "").strip()
            schema_name = (item.schema_name or "").strip()
            if not table_name or not schema_name:
                continue
            key = (
                int(item.datasource_id),
                schema_name.upper(),
                table_name.upper(),
            )
            unique.setdefault(
                key,
                BackupConfigItem(
                    datasource_id=int(item.datasource_id),
                    schema_name=schema_name,
                    table_name=table_name,
                ),
            )
        return unique

    def create_backup_config(
        self,
        config_name: str,
        remark: str,
        items: List[BackupConfigItem],
    ) -> int:
        """新建一份可跨数据源/Schema 的命名配置。"""
        name = (config_name or "").strip()
        if not name:
            raise ValueError("配置名称不能为空。")
        unique = self._normalize_config_items(items)
        if not unique:
            raise ValueError("配置至少需要包含一张表。")

        now = self._now_str()
        with self._connect() as conn:
            try:
                cursor = conn.execute(
                    "INSERT INTO t_backup_config_global "
                    "(config_name, remark, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?)",
                    (name, (remark or "").strip(), now, now),
                )
            except sqlite3.IntegrityError as exc:
                raise ValueError(f"配置名称已存在：{name}") from exc
            config_id = int(cursor.lastrowid)
            self._insert_config_items(conn, config_id, unique.values())
            return config_id

    def update_backup_config(
        self,
        config_id: int,
        config_name: str,
        remark: str,
        items: List[BackupConfigItem],
    ) -> None:
        """更新跨库配置的名称、备注与表清单。"""
        name = (config_name or "").strip()
        if not name:
            raise ValueError("配置名称不能为空。")
        unique = self._normalize_config_items(items)
        if not unique:
            raise ValueError("配置至少需要包含一张表。")

        with self._connect() as conn:
            exists = conn.execute(
                "SELECT 1 FROM t_backup_config_global WHERE id = ?",
                (config_id,),
            ).fetchone()
            if not exists:
                raise ValueError("配置不存在或已被删除。")
            try:
                conn.execute(
                    "UPDATE t_backup_config_global "
                    "SET config_name = ?, remark = ?, updated_at = ? "
                    "WHERE id = ?",
                    (name, (remark or "").strip(), self._now_str(), config_id),
                )
            except sqlite3.IntegrityError as exc:
                raise ValueError(f"配置名称已存在：{name}") from exc
            conn.execute(
                "DELETE FROM t_backup_config_item WHERE config_id = ?",
                (config_id,),
            )
            self._insert_config_items(conn, config_id, unique.values())

    @staticmethod
    def _insert_config_items(
        conn: sqlite3.Connection,
        config_id: int,
        items,
    ) -> None:
        for item in items:
            conn.execute(
                "INSERT OR IGNORE INTO t_backup_config_item "
                "(config_id, datasource_id, schema_name, table_name) "
                "VALUES (?, ?, ?, ?)",
                (
                    config_id,
                    int(item.datasource_id),
                    item.schema_name,
                    item.table_name,
                ),
            )

    def list_backup_configs(self) -> List[BackupTableConfigSummary]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT c.id, c.config_name, c.remark,
                       c.created_at, c.updated_at,
                       COUNT(i.id) AS table_count,
                       COUNT(DISTINCT i.datasource_id) AS datasource_count
                FROM t_backup_config_global c
                LEFT JOIN t_backup_config_item i ON i.config_id = c.id
                GROUP BY c.id
                ORDER BY c.updated_at DESC, c.id DESC
                """
            ).fetchall()
        return [
            BackupTableConfigSummary(
                id=int(r["id"]),
                config_name=str(r["config_name"]),
                remark=str(r["remark"] or ""),
                table_count=int(r["table_count"]),
                datasource_count=int(r["datasource_count"]),
                created_at=str(r["created_at"]),
                updated_at=str(r["updated_at"]),
            )
            for r in rows
        ]

    def get_backup_config(
        self, config_id: int
    ) -> Optional[BackupTableConfigSummary]:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT c.id, c.config_name, c.remark,
                       c.created_at, c.updated_at,
                       COUNT(i.id) AS table_count,
                       COUNT(DISTINCT i.datasource_id) AS datasource_count
                FROM t_backup_config_global c
                LEFT JOIN t_backup_config_item i ON i.config_id = c.id
                WHERE c.id = ?
                GROUP BY c.id
                """,
                (config_id,),
            ).fetchone()
        if not row:
            return None
        return BackupTableConfigSummary(
            id=int(row["id"]),
            config_name=str(row["config_name"]),
            remark=str(row["remark"] or ""),
            table_count=int(row["table_count"]),
            datasource_count=int(row["datasource_count"]),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
        )

    def get_backup_config_items(
        self, config_id: int
    ) -> List[BackupConfigItem]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT i.datasource_id, i.schema_name, i.table_name,
                       COALESCE(d.conn_name, '') AS datasource_name
                FROM t_backup_config_item i
                LEFT JOIN t_datasource d ON d.id = i.datasource_id
                WHERE i.config_id = ?
                ORDER BY d.conn_name, i.schema_name, i.table_name
                """,
                (config_id,),
            ).fetchall()
        return [
            BackupConfigItem(
                datasource_id=int(r["datasource_id"]),
                schema_name=str(r["schema_name"]),
                table_name=str(r["table_name"]),
                datasource_name=str(r["datasource_name"] or ""),
            )
            for r in rows
        ]

    def delete_backup_config(self, config_id: int) -> None:
        with self._connect() as conn:
            conn.execute(
                "DELETE FROM t_backup_config_item WHERE config_id = ?",
                (config_id,),
            )
            conn.execute(
                "DELETE FROM t_backup_config_global WHERE id = ?",
                (config_id,),
            )

    # ------------------------------------------------------------------
    # 版本快照映射 CRUD
    # ------------------------------------------------------------------
    def upsert_backup_record(self, record: BackupVersionRecord) -> int:
        created_at = record.created_at or self._now_str()
        with self._connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO t_backup_version (
                    version_tag, remark, datasource_id, schema_name,
                    source_table, backup_table, row_count, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(datasource_id, schema_name, version_tag, source_table)
                DO UPDATE SET
                    remark = excluded.remark,
                    backup_table = excluded.backup_table,
                    row_count = excluded.row_count,
                    created_at = excluded.created_at
                """,
                (
                    record.version_tag,
                    record.remark,
                    record.datasource_id,
                    record.schema_name,
                    record.source_table,
                    record.backup_table,
                    record.row_count,
                    created_at,
                ),
            )
            return int(cursor.lastrowid or 0)

    def get_backup_record(
        self,
        datasource_id: int,
        schema_name: str,
        version_tag: str,
        source_table: str,
    ) -> Optional[BackupVersionRecord]:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM t_backup_version
                WHERE datasource_id = ? AND schema_name = ?
                  AND version_tag = ? AND source_table = ?
                """,
                (datasource_id, schema_name, version_tag, source_table),
            ).fetchone()
        if not row:
            return None
        return self._row_to_backup_record(row)

    def list_backup_versions(self, datasource_id: int) -> List[BackupVersionSummary]:
        """按数据源列出所有历史版本摘要（按创建时间倒序）。"""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT
                    datasource_id,
                    schema_name,
                    version_tag,
                    MAX(remark) AS remark,
                    COUNT(*) AS table_count,
                    MAX(created_at) AS created_at
                FROM t_backup_version
                WHERE datasource_id = ?
                GROUP BY datasource_id, schema_name, version_tag
                ORDER BY MAX(created_at) DESC, version_tag DESC
                """,
                (datasource_id,),
            ).fetchall()
        return [
            BackupVersionSummary(
                datasource_id=r["datasource_id"],
                schema_name=r["schema_name"],
                version_tag=r["version_tag"],
                remark=r["remark"] or "",
                table_count=r["table_count"],
                created_at=r["created_at"],
            )
            for r in rows
        ]

    def list_backup_versions_by_tag(
        self, version_tag: str
    ) -> List[BackupVersionSummary]:
        """列出某个版本号在所有数据源/Schema 下的记录分组。"""
        tag = (version_tag or "").strip()
        if not tag:
            return []
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT
                    datasource_id,
                    schema_name,
                    version_tag,
                    MAX(remark) AS remark,
                    COUNT(*) AS table_count,
                    MAX(created_at) AS created_at
                FROM t_backup_version
                WHERE version_tag = ?
                GROUP BY datasource_id, schema_name, version_tag
                ORDER BY datasource_id, schema_name
                """,
                (tag,),
            ).fetchall()
        return [
            BackupVersionSummary(
                datasource_id=r["datasource_id"],
                schema_name=r["schema_name"],
                version_tag=r["version_tag"],
                remark=r["remark"] or "",
                table_count=r["table_count"],
                created_at=r["created_at"],
            )
            for r in rows
        ]

    def list_backup_source_datasource_ids(
        self, backup_schema: str
    ) -> List[int]:
        """找出备份表位于指定备份 Schema/库下的源数据源 ID。"""
        prefix = f"{(backup_schema or '').strip()}."
        if prefix == ".":
            return []
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT DISTINCT datasource_id FROM t_backup_version "
                "WHERE substr(backup_table, 1, ?) = ?",
                (len(prefix), prefix),
            ).fetchall()
        return [int(r["datasource_id"]) for r in rows]

    def delete_backup_records_by_backup_schema(
        self, backup_schema: str
    ) -> int:
        """删除指向指定备份 Schema/库的版本记录，返回删除条数。"""
        prefix = f"{(backup_schema or '').strip()}."
        if prefix == ".":
            return 0
        with self._connect() as conn:
            cursor = conn.execute(
                "DELETE FROM t_backup_version "
                "WHERE substr(backup_table, 1, ?) = ?",
                (len(prefix), prefix),
            )
            return int(cursor.rowcount or 0)

    def list_backup_tables(
        self, datasource_id: int, schema_name: str, version_tag: str
    ) -> List[BackupVersionRecord]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM t_backup_version
                WHERE datasource_id = ? AND schema_name = ? AND version_tag = ?
                ORDER BY source_table ASC
                """,
                (datasource_id, schema_name, version_tag),
            ).fetchall()
        return [self._row_to_backup_record(r) for r in rows]

    def delete_backup_version(
        self, datasource_id: int, schema_name: str, version_tag: str
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                DELETE FROM t_backup_version
                WHERE datasource_id = ? AND schema_name = ? AND version_tag = ?
                """,
                (datasource_id, schema_name, version_tag),
            )

    @staticmethod
    def _row_to_backup_record(row: sqlite3.Row) -> BackupVersionRecord:
        return BackupVersionRecord(
            id=row["id"],
            version_tag=row["version_tag"],
            remark=row["remark"] or "",
            datasource_id=row["datasource_id"],
            schema_name=row["schema_name"],
            source_table=row["source_table"],
            backup_table=row["backup_table"],
            row_count=row["row_count"],
            created_at=row["created_at"],
        )
