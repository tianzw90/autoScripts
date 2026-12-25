"""常用 SQL 管理模块测试：存储逻辑、占位符与界面链路。"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QApplication,
    QMessageBox,
)

from niuma.modules.sqlbook.module import SqlBookModule  # noqa: E402
from niuma.modules.sqlbook.store import (  # noqa: E402
    ALL_CATEGORY,
    DEFAULT_CATEGORIES,
    UNCATEGORIZED,
    SqlBookStore,
    extract_placeholders,
    normalize_data,
    normalize_tags,
    render_sql,
)
from niuma.modules.sqlbook.views.placeholder_dialog import (  # noqa: E402
    PlaceholderDialog,
)


class TestSqlBookStore(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.store = SqlBookStore(base_dir=self.base)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_defaults_seeded_when_file_missing(self) -> None:
        self.assertEqual(self.store.categories(), DEFAULT_CATEGORIES)
        self.assertEqual(len(self.store.entries()), 4)
        self.assertFalse(self.store.exists())

    def test_add_rename_and_delete_category(self) -> None:
        self.assertEqual(self.store.add_category(" 工具 "), "工具")
        with self.assertRaises(ValueError):
            self.store.add_category("工具")
        with self.assertRaises(ValueError):
            self.store.add_category("  ")

        entry = self.store.create_entry("测试", "工具", "a,b", "说明", "SELECT 1;")
        self.assertEqual(entry["category"], "工具")
        self.assertEqual(entry["tags"], ["a", "b"])

        renamed = self.store.rename_category("工具", "常用工具")
        self.assertEqual(renamed, "常用工具")
        self.assertEqual(self.store.get_entry(entry["id"])["category"], "常用工具")
        with self.assertRaises(ValueError):
            self.store.rename_category("常用工具", "查询")

        moved = self.store.delete_category("常用工具")
        self.assertEqual(moved, 1)
        self.assertNotIn("常用工具", self.store.categories())
        self.assertIn(UNCATEGORIZED, self.store.categories())
        self.assertEqual(
            self.store.get_entry(entry["id"])["category"], UNCATEGORIZED
        )

        # 「未分类」下还有 SQL 时不允许删除
        with self.assertRaises(ValueError):
            self.store.delete_category(UNCATEGORIZED)

    def test_keep_at_least_one_category(self) -> None:
        store = SqlBookStore(path=self.base / "only.json")
        store.data["categories"] = ["A", "B"]
        store.data["entries"] = []
        self.assertEqual(store.delete_category("B"), 0)
        self.assertEqual(store.categories(), ["A"])
        with self.assertRaises(ValueError):
            store.delete_category("A")

    def test_create_update_delete_entry(self) -> None:
        with self.assertRaises(ValueError):
            self.store.create_entry("", "查询", "", "", "SELECT 1")
        with self.assertRaises(ValueError):
            self.store.create_entry("标题", "查询", "", "", "   ")

        entry = self.store.create_entry(
            "查表", "查询", "oracle, 索引，oracle", " 说明 ", "SELECT 1;"
        )
        self.assertEqual(entry["tags"], ["oracle", "索引"])
        self.assertEqual(entry["description"], "说明")

        unchanged = self.store.update_entry(
            entry["id"],
            entry["title"],
            entry["category"],
            "oracle, 索引",
            "说明",
            "SELECT 1;",
        )
        self.assertEqual(unchanged["updated_at"], entry["updated_at"])

        updated = self.store.update_entry(
            entry["id"], "查表2", "新分类", "x", "新说明", "SELECT 2;"
        )
        self.assertEqual(updated["title"], "查表2")
        self.assertEqual(updated["category"], "新分类")
        self.assertIn("新分类", self.store.categories())
        self.assertGreaterEqual(updated["updated_at"], entry["updated_at"])

        with self.assertRaises(KeyError):
            self.store.update_entry("missing", "t", "查询", "", "", "SELECT 1")

        self.assertTrue(self.store.delete_entry(entry["id"]))
        self.assertFalse(self.store.delete_entry(entry["id"]))

    def test_filter_entries(self) -> None:
        self.store.create_entry(
            "专门排查锁表", "排障", "oralce,锁", "说明", "select * from v$lock;"
        )
        all_rows = self.store.filter_entries()
        self.assertEqual(len(all_rows), 5)
        self.assertEqual(
            len(self.store.filter_entries(category=ALL_CATEGORY)), 5
        )

        oracle_rows = self.store.filter_entries(category="排障")
        self.assertTrue(oracle_rows)
        self.assertTrue(all(r["category"] == "排障" for r in oracle_rows))

        keyword_rows = self.store.filter_entries(keyword="V$LOCK")
        self.assertEqual(len(keyword_rows), 1)
        self.assertEqual(keyword_rows[0]["title"], "专门排查锁表")

        tag_rows = self.store.filter_entries(keyword="锁")
        self.assertEqual(len(tag_rows), 1)

    def test_placeholders_and_render(self) -> None:
        sql = "SELECT * FROM {{schema}}.{{ table }} WHERE a='{{schema}}' AND b={{x}}"
        self.assertEqual(extract_placeholders(sql), ["schema", "table", "x"])
        rendered = render_sql(
            sql, {"schema": "SCF", "table": "T1", "x": ""}
        )
        self.assertEqual(
            rendered,
            "SELECT * FROM SCF.T1 WHERE a='SCF' AND b={{x}}",
        )

    def test_persistence_and_corrupt_file_fallback(self) -> None:
        self.store.add_category("持久化")
        self.store.save()
        reloaded = SqlBookStore(base_dir=self.base)
        self.assertIn("持久化", reloaded.categories())

        self.store.path.write_text("{bad json", encoding="utf-8")
        fallback = SqlBookStore(base_dir=self.base)
        self.assertEqual(len(fallback.entries()), 4)

    def test_export_and_import_merge(self) -> None:
        export_path = self.base / "export.json"
        count = self.store.export_json(export_path)
        self.assertEqual(count, 4)
        payload = json.loads(export_path.read_text(encoding="utf-8"))
        self.assertIn("entries", payload)
        self.assertIn("categories", payload)

        target = SqlBookStore(path=self.base / "target.json")
        # 目标库先放一条同「标题+分类」但不同 id 的记录，验证覆盖更新
        existing = self.store.entries()[0]
        target.data = normalize_data(
            {
                "categories": ["目标独有"],
                "entries": [
                    {
                        "id": "custom-id",
                        "title": existing["title"],
                        "category": existing["category"],
                        "tags": [],
                        "description": "旧说明",
                        "sql": "SELECT 0;",
                        "created_at": existing["created_at"],
                        "updated_at": existing["created_at"],
                    }
                ],
            }
        )
        summary = target.import_json(export_path)
        self.assertEqual(summary["added"], 3)
        self.assertEqual(summary["updated"], 1)
        self.assertEqual(summary["categories_added"], 3)
        self.assertEqual(target.get_entry("custom-id")["sql"], existing["sql"])
        self.assertEqual(len(target.entries()), 4)

        summary_again = target.import_json(export_path)
        self.assertEqual(summary_again["added"], 0)
        self.assertEqual(summary_again["updated"], 4)
        self.assertEqual(len(target.entries()), 4)

        bad = self.base / "bad.json"
        bad.write_text("[]", encoding="utf-8")
        with self.assertRaises(ValueError):
            target.import_json(bad)
        with self.assertRaises(ValueError):
            target.import_json(self.base / "missing.json")

    def test_normalize_tags(self) -> None:
        self.assertEqual(normalize_tags(" a, b，a; c\n "), ["a", "b", "c"])
        self.assertEqual(normalize_tags(["x", " x ", ""]), ["x"])
        self.assertEqual(normalize_tags(None), [])


class TestSqlBookModule(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.store = SqlBookStore(base_dir=self.base)
        self.logs = []
        self.module = SqlBookModule(
            lambda level, message: self.logs.append((level, message)),
            store=self.store,
        )

    def tearDown(self) -> None:
        self.module.deleteLater()
        self.app.processEvents()
        self.tmp.cleanup()

    def _row_titles(self):
        table = self.module.tbl_entries
        return [
            table.item(row, 0).text() for row in range(table.rowCount())
        ]

    def test_initial_state_loads_defaults(self) -> None:
        self.assertEqual(self.module.tbl_entries.rowCount(), 4)
        self.assertEqual(self.module.lbl_list_info.text(), "4 条")
        root = self.module.tree_categories.topLevelItem(0)
        self.assertEqual(root.text(0), "全部 (4)")
        self.assertEqual(root.childCount(), 4)
        self.assertIsNotNone(self.module._current_id)
        self.assertTrue(self.module.ed_title.text())
        self.assertFalse(self.module._dirty)
        self.assertTrue(self.module.btn_delete.isEnabled())

    def test_new_and_save_entry(self) -> None:
        module = self.module
        module._new_current()
        self.assertIsNone(module._current_id)
        self.assertEqual(module.lbl_editor_title.text(), "新建 SQL")

        module.ed_title.setText("测试查询")
        module.cb_category.setCurrentIndex(module.cb_category.findText("查询"))
        module.ed_tags.setText("oracle, 测试，oracle")
        module.ed_desc.setText("仅用于测试")
        module.ed_sql.setPlainText("SELECT * FROM t WHERE id = {{id}};")
        self.assertTrue(module._dirty)
        self.assertIn("*", module.lbl_editor_title.text())

        self.assertTrue(module._save_current())
        self.assertFalse(module._dirty)
        self.assertIsNotNone(module._current_id)
        self.assertTrue(self.store.path.exists())

        saved = self.store.get_entry(module._current_id)
        self.assertIsNotNone(saved)
        self.assertEqual(saved["tags"], ["oracle", "测试"])
        self.assertEqual(module.tbl_entries.rowCount(), 5)
        self.assertIn("测试查询", self._row_titles())
        self.assertIn(("SUCCESS", "已保存 SQL「测试查询」（新建）。"), self.logs)

        # 重新从磁盘加载仍存在
        reloaded = SqlBookStore(base_dir=self.base)
        self.assertTrue(
            any(e["title"] == "测试查询" for e in reloaded.entries())
        )

    def test_search_and_category_filter(self) -> None:
        module = self.module
        module.ed_search.setText("索引")
        self.assertEqual(module.tbl_entries.rowCount(), 1)
        self.assertEqual(module.ed_title.text(), "查询表索引信息")

        module.ed_search.clear()
        self.assertEqual(module.tbl_entries.rowCount(), 4)

        root = module.tree_categories.topLevelItem(0)
        target = None
        for index in range(root.childCount()):
            child = root.child(index)
            if child.data(0, Qt.ItemDataRole.UserRole) == "排障":
                target = child
                break
        self.assertIsNotNone(target)
        module.tree_categories.setCurrentItem(target)
        self.app.processEvents()
        self.assertEqual(module.tbl_entries.rowCount(), 1)
        self.assertEqual(module.tbl_entries.item(0, 1).text(), "排障")

    def test_copy_sql_without_placeholders(self) -> None:
        module = self.module
        titles = self._row_titles()
        row = titles.index("查看数据库版本")
        module.tbl_entries.setCurrentCell(row, 0)
        self.app.processEvents()
        self.assertEqual(module.ed_title.text(), "查看数据库版本")

        module._copy_sql()
        clipboard = QApplication.clipboard()
        self.assertEqual(clipboard.text(), "SELECT version();")
        self.assertTrue(
            any("已复制 SQL「查看数据库版本」" in msg for _lvl, msg in self.logs)
        )

    def test_delete_entry(self) -> None:
        module = self.module
        module.tbl_entries.setCurrentCell(0, 0)
        self.app.processEvents()
        target_title = module.ed_title.text()
        target_id = module._current_id
        self.assertIsNotNone(target_id)

        with mock.patch(
            "niuma.modules.sqlbook.module.QMessageBox.question",
            return_value=QMessageBox.StandardButton.Yes,
        ):
            module._delete_current()
        self.assertIsNone(self.store.get_entry(target_id))
        self.assertEqual(module.tbl_entries.rowCount(), 3)
        self.assertNotIn(target_title, self._row_titles())
        saved = SqlBookStore(base_dir=self.base)
        self.assertEqual(len(saved.entries()), 3)

    def test_placeholder_dialog_renders_preview(self) -> None:
        sql = "SELECT * FROM {{schema}}.{{table}};"
        dialog = PlaceholderDialog(sql, ["schema", "table"], self.module)
        self.assertEqual(dialog.rendered_sql(), sql)
        dialog._edits["schema"].setText("SCF")
        dialog._edits["table"].setText("ORDERS")
        self.assertEqual(
            dialog.rendered_sql(), "SELECT * FROM SCF.ORDERS;"
        )
        self.assertEqual(
            dialog.preview.toPlainText(), "SELECT * FROM SCF.ORDERS;"
        )
        dialog.deleteLater()


if __name__ == "__main__":
    unittest.main()
