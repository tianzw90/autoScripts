"""数据库模块 SQL 生成测试：普通值、大 BLOB 分块与方言差异。"""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

from niuma.modules.dbdiff.core.data_diff_engine import diff_table_data
from niuma.modules.dbdiff.core.dialect_adapter import get_dialect
from niuma.modules.dbdiff.core.dml_builder import (
    build_ignore_dupkey_hint,
    build_insert_statement,
    build_update_statement,
    resolve_insert_dupkey_hint,
)
from niuma.modules.dbdiff.core.models import ColumnMeta, IndexMeta, TableMeta
from niuma.modules.dbdiff.core.sql_serializer import (
    UnsupportedSqlValueError,
    is_large_binary,
    serialize_value,
)


class TestBlobChunkExport(unittest.TestCase):
    def test_small_blob_insert_stays_plain(self) -> None:
        stmt = build_insert_statement(
            '"T"',
            [("ID_", '"ID_"'), ("B_", '"B_"')],
            {"ID_": 1, "B_": b"\x01\xff"},
            "DAMENG",
        )
        self.assertIsNone(stmt.error)
        self.assertFalse(stmt.chunked)
        self.assertIn('INSERT INTO "T"', stmt.sql)
        self.assertIn("HEXTORAW('01FF')", stmt.sql)

    def test_large_blob_insert_uses_plsql_block(self) -> None:
        data = bytes(range(256)) * 8  # 2048 字节
        stmt = build_insert_statement(
            '"T"',
            [("ID_", '"ID_"'), ("B_", '"B_"')],
            {"ID_": 1, "B_": data},
            "DAMENG",
        )
        self.assertIsNone(stmt.error)
        self.assertTrue(stmt.chunked)
        self.assertIn("DECLARE", stmt.sql)
        self.assertIn("v_blob_1 BLOB;", stmt.sql)
        self.assertIn("RETURNING", stmt.sql)
        self.assertEqual(stmt.sql.count("DBMS_LOB.WRITEAPPEND"), 3)
        self.assertIn(
            "HEXTORAW('" + data[:1000].hex().upper() + "')", stmt.sql
        )
        self.assertIn(
            "HEXTORAW('" + data[-48:].hex().upper() + "')", stmt.sql
        )
        self.assertIn("v_blob_1, 48,", stmt.sql)

    def test_mysql_large_blob_keeps_hex_literal(self) -> None:
        data = b"x" * 5000
        stmt = build_insert_statement(
            "`T`",
            [("ID_", "`ID_`"), ("B_", "`B_`")],
            {"ID_": 1, "B_": data},
            "MYSQL",
        )
        self.assertIsNone(stmt.error)
        self.assertFalse(stmt.chunked)
        self.assertIn("X'", stmt.sql)
        self.assertNotIn("DBMS_LOB", stmt.sql)

    def test_large_blob_update_uses_select_for_update(self) -> None:
        data = b"y" * 1500
        stmt = build_update_statement(
            '"T"',
            [("B_", '"B_"', data), ("N_", '"N_"', "x")],
            '"ID_" = 1',
            "ORACLE",
        )
        self.assertIsNone(stmt.error)
        self.assertTrue(stmt.chunked)
        self.assertIn(
            'UPDATE "T" SET "B_" = EMPTY_BLOB(), "N_" = \'x\' '
            'WHERE "ID_" = 1;',
            stmt.sql,
        )
        self.assertIn(
            'SELECT "B_" INTO v_blob_1 FROM "T" WHERE "ID_" = 1 FOR UPDATE;',
            stmt.sql,
        )
        self.assertEqual(stmt.sql.count("DBMS_LOB.WRITEAPPEND"), 2)

    def test_blob_over_cap_is_skipped(self) -> None:
        with patch(
            "niuma.modules.dbdiff.core.dml_builder.MAX_CHUNKED_BLOB_BYTES",
            100,
        ):
            stmt = build_insert_statement(
                '"T"',
                [("ID_", '"ID_"'), ("B_", '"B_"')],
                {"ID_": 1, "B_": b"x" * 1001},
                "DAMENG",
            )
        self.assertIsNotNone(stmt.error)
        self.assertIn("dexp/dimp", stmt.error)

    def test_large_blob_still_rejected_by_plain_serializer(self) -> None:
        with self.assertRaises(UnsupportedSqlValueError):
            serialize_value(b"x" * 1001, "ORACLE")
        self.assertTrue(is_large_binary(b"x" * 1001, "DM8"))
        self.assertFalse(is_large_binary(b"x" * 1001, "MYSQL"))


def _meta_with_key(
    table_name: str,
    pk_cols: list,
    unique_indexes: list = (),
) -> TableMeta:
    columns = {
        name: ColumnMeta(name, name, "STRING", "VARCHAR2", length=64)
        for name in ["ID", "NAME", "ROLE_ID", "PERMISSION_ID"]
    }
    for key in pk_cols:
        columns[key].nullable = False
    return TableMeta(
        schema="S",
        table_name=table_name,
        primary_keys=list(pk_cols),
        columns=columns,
        indexes=[
            IndexMeta(f"UK_{i}", True, list(cols))
            for i, cols in enumerate(unique_indexes, start=1)
        ],
    )


class TestIgnoreDupkeyHint(unittest.TestCase):
    def test_hint_text_matches_oracle_dameng_syntax(self) -> None:
        hint = build_ignore_dupkey_hint("DAMENG", "SYS_PERMISSION", ["ID"])
        self.assertEqual(
            hint,
            "/*+ IGNORE_ROW_ON_DUPKEY_INDEX(SYS_PERMISSION(ID)) */",
        )
        self.assertEqual(
            build_ignore_dupkey_hint("ORACLE", "SYS_PERMISSION", ["ID"]),
            hint,
        )

    def test_hint_not_generated_for_mysql_or_missing_key(self) -> None:
        self.assertEqual(
            build_ignore_dupkey_hint("MYSQL", "SYS_PERMISSION", ["ID"]), ""
        )
        self.assertEqual(
            build_ignore_dupkey_hint("DAMENG", "SYS_PERMISSION", []), ""
        )

    def test_plain_insert_embeds_hint_after_insert_keyword(self) -> None:
        stmt = build_insert_statement(
            '"SYS_PERMISSION"',
            [("ID", '"ID"'), ("NAME", '"NAME"')],
            {"ID": "1", "NAME": "perm"},
            "DAMENG",
            ignore_dupkey_hint=build_ignore_dupkey_hint(
                "DAMENG", "SYS_PERMISSION", ["ID"]
            ),
        )
        self.assertIsNone(stmt.error)
        self.assertTrue(
            stmt.sql.startswith(
                "INSERT /*+ IGNORE_ROW_ON_DUPKEY_INDEX(SYS_PERMISSION(ID)) */ "
                'INTO "SYS_PERMISSION"'
            ),
            stmt.sql,
        )

    def test_chunked_blob_insert_skips_hint(self) -> None:
        data = b"x" * 1500
        stmt = build_insert_statement(
            '"T_BLOB"',
            [("ID", '"ID"'), ("NAME", '"NAME"')],
            {"ID": "1", "NAME": data},
            "ORACLE",
            ignore_dupkey_hint=build_ignore_dupkey_hint(
                "ORACLE", "T_BLOB", ["ID"]
            ),
        )
        self.assertTrue(stmt.chunked)
        self.assertNotIn("IGNORE_ROW_ON_DUPKEY_INDEX", stmt.sql)

    def test_resolve_prefers_matching_pk_then_unique_index(self) -> None:
        meta = _meta_with_key("SYS_PERMISSION", ["ID"])
        self.assertEqual(
            resolve_insert_dupkey_hint(
                "DAMENG", "SYS_PERMISSION", ["ID"], (meta,)
            ),
            "/*+ IGNORE_ROW_ON_DUPKEY_INDEX(SYS_PERMISSION(ID)) */",
        )
        # 临时联合键没有对应唯一索引时不生成提示
        self.assertEqual(
            resolve_insert_dupkey_hint(
                "DAMENG", "SYS_PERMISSION", ["ID", "NAME"], (meta,)
            ),
            "",
        )
        # 唯一索引列与临时键一致时用唯一索引列生成提示
        unique_meta = _meta_with_key(
            "SYS_PERMISSION", [], unique_indexes=[["ID", "NAME"]]
        )
        self.assertEqual(
            resolve_insert_dupkey_hint(
                "DAMENG", "SYS_PERMISSION", ["ID", "NAME"], (unique_meta,)
            ),
            "/*+ IGNORE_ROW_ON_DUPKEY_INDEX(SYS_PERMISSION(ID, NAME)) */",
        )

    def test_diff_engine_insert_carries_hint_for_dameng(self) -> None:
        old_meta = _meta_with_key("SYS_PERMISSION", ["ID"])
        new_meta = _meta_with_key("SYS_PERMISSION", ["ID"])

        old_client = MagicMock()
        old_client.db_type = "DAMENG"
        old_client.dialect = get_dialect("DAMENG")
        old_client.iter_row_hashes.return_value = iter([])

        new_client = MagicMock()
        new_client.db_type = "DAMENG"
        new_client.dialect = get_dialect("DAMENG")
        new_client.iter_row_hashes.return_value = iter([((1,), "AAA")])
        new_client.fetch_rows_by_pks.return_value = {
            (1,): {"ID": "1", "NAME": "perm"}
        }

        res = diff_table_data(
            old_client,
            "S",
            old_meta,
            new_client,
            "S",
            new_meta,
            include_schema=False,
        )
        self.assertEqual(res.insert_count, 1)
        self.assertIn(
            "INSERT /*+ IGNORE_ROW_ON_DUPKEY_INDEX(SYS_PERMISSION(ID)) */ "
            'INTO "SYS_PERMISSION"',
            res.insert_sqls[0],
        )

    def test_diff_engine_skips_hint_for_mysql_and_unmatched_custom_pk(self) -> None:
        old_meta = _meta_with_key("SYS_PERMISSION", ["ID"])
        new_meta = _meta_with_key("SYS_PERMISSION", ["ID"])

        for db_type in ("MYSQL", "DAMENG"):
            old_client = MagicMock()
            old_client.db_type = db_type
            old_client.dialect = get_dialect(db_type)
            old_client.iter_row_hashes.return_value = iter([])

            new_client = MagicMock()
            new_client.db_type = db_type
            new_client.dialect = get_dialect(db_type)
            new_client.iter_row_hashes.return_value = iter([(("1", "perm"), "AAA")])
            new_client.fetch_rows_by_pks.return_value = {
                ("1", "perm"): {"ID": "1", "NAME": "perm"}
            }

            res = diff_table_data(
                old_client,
                "S",
                old_meta,
                new_client,
                "S",
                new_meta,
                custom_pks=["ID", "NAME"],
                include_schema=False,
            )
            self.assertEqual(res.insert_count, 1)
            self.assertNotIn("IGNORE_ROW_ON_DUPKEY_INDEX", res.insert_sqls[0])


if __name__ == "__main__":
    unittest.main()
