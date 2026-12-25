"""常用 SQL 本地数据存储：分类、条目、筛选、占位符与 JSON 导入导出。"""

from __future__ import annotations

import json
import os
import re
import tempfile
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from niuma.paths import config_dir


DATA_VERSION = 1
DATA_FILE_NAME = "sql_book.json"
UNCATEGORIZED = "未分类"
ALL_CATEGORY = "__all__"

# {{变量名}}：变量名允许中文、字母、数字、下划线、点与短横线
PLACEHOLDER_RE = re.compile(r"\{\{\s*([^{}\s]+)\s*\}\}")

DEFAULT_CATEGORIES: List[str] = ["查询", "更新", "排障", "结构"]

DEFAULT_ENTRIES: List[Dict[str, Any]] = [
    {
        "title": "查看数据库版本",
        "category": "排障",
        "tags": ["基础"],
        "description": "连接后确认当前数据库类型与版本",
        "sql": "SELECT version();",
    },
    {
        "title": "按状态统计数据量",
        "category": "查询",
        "tags": ["统计"],
        "description": "按状态分组统计行数，表名用占位符传入",
        "sql": (
            "SELECT status, COUNT(*) AS cnt\n"
            "FROM {{schema}}.{{table}}\n"
            "GROUP BY status\n"
            "ORDER BY cnt DESC;"
        ),
    },
    {
        "title": "查询表索引信息",
        "category": "结构",
        "tags": ["Oracle", "索引"],
        "description": "查看指定表在 Oracle 中的索引列与顺序",
        "sql": (
            "SELECT index_name, column_name, column_position\n"
            "FROM all_ind_columns\n"
            "WHERE table_owner = UPPER('{{schema}}')\n"
            "  AND table_name = UPPER('{{table}}')\n"
            "ORDER BY index_name, column_position;"
        ),
    },
    {
        "title": "更新前检查影响行数",
        "category": "更新",
        "tags": ["安全", "更新"],
        "description": "执行 UPDATE/DELETE 前先确认命中行数",
        "sql": (
            "SELECT COUNT(*) AS affected_rows\n"
            "FROM {{schema}}.{{table}}\n"
            "WHERE {{condition}};"
        ),
    },
]


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def normalize_tags(raw: Any) -> List[str]:
    """把逗号/分号/换行分隔的字符串或列表规整为去重标签列表。"""
    if isinstance(raw, str):
        parts: List[Any] = re.split(r"[,，;；\n]+", raw)
    elif isinstance(raw, (list, tuple, set)):
        parts = list(raw)
    else:
        parts = []
    tags: List[str] = []
    seen = set()
    for part in parts:
        tag = str(part).strip()
        if tag and tag not in seen:
            seen.add(tag)
            tags.append(tag)
    return tags


def extract_placeholders(sql: str) -> List[str]:
    """按出现顺序返回 SQL 中的占位符变量名（去重）。"""
    names: List[str] = []
    seen = set()
    for match in PLACEHOLDER_RE.finditer(sql or ""):
        name = match.group(1)
        if name not in seen:
            seen.add(name)
            names.append(name)
    return names


def render_sql(sql: str, values: Dict[str, Any]) -> str:
    """用给定值替换占位符；未提供或留空的变量保留原占位符。"""

    def replace(match: re.Match[str]) -> str:
        name = match.group(1)
        value = values.get(name)
        if value is None:
            return match.group(0)
        text = str(value)
        if text == "":
            return match.group(0)
        return text

    return PLACEHOLDER_RE.sub(replace, sql or "")


def _atomic_write_json(path: Path, payload: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent), prefix=path.name, suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def normalize_data(raw: Any) -> Dict[str, Any]:
    """把任意外部/落盘数据规整为内部结构（不抛异常，缺失项补默认）。"""
    if not isinstance(raw, dict):
        return _default_data()

    categories: List[str] = []
    seen_cats = set()
    raw_cats = raw.get("categories")
    if isinstance(raw_cats, list):
        for item in raw_cats:
            name = str(item or "").strip()
            if name and name not in seen_cats:
                seen_cats.add(name)
                categories.append(name)

    entries: List[Dict[str, Any]] = []
    seen_ids = set()
    raw_entries = raw.get("entries")
    if isinstance(raw_entries, list):
        for item in raw_entries:
            if not isinstance(item, dict):
                continue
            title = str(item.get("title") or "").strip()
            sql = str(item.get("sql") or "")
            if not title and not sql.strip():
                continue
            category = str(item.get("category") or "").strip() or UNCATEGORIZED
            if category not in seen_cats:
                seen_cats.add(category)
                categories.append(category)
            entry_id = str(item.get("id") or "").strip() or uuid.uuid4().hex
            while entry_id in seen_ids:
                entry_id = uuid.uuid4().hex
            seen_ids.add(entry_id)
            created_at = str(item.get("created_at") or "").strip() or _now()
            updated_at = str(item.get("updated_at") or "").strip() or created_at
            entries.append(
                {
                    "id": entry_id,
                    "title": title,
                    "category": category,
                    "tags": normalize_tags(item.get("tags")),
                    "description": str(item.get("description") or "").strip(),
                    "sql": sql,
                    "created_at": created_at,
                    "updated_at": updated_at,
                }
            )

    if not categories:
        categories = [UNCATEGORIZED]

    return {
        "version": DATA_VERSION,
        "categories": categories,
        "entries": entries,
    }


def _default_data() -> Dict[str, Any]:
    now = _now()
    entries: List[Dict[str, Any]] = []
    for raw in DEFAULT_ENTRIES:
        entries.append(
            {
                "id": uuid.uuid4().hex,
                "title": raw["title"],
                "category": raw["category"],
                "tags": list(raw["tags"]),
                "description": raw["description"],
                "sql": raw["sql"],
                "created_at": now,
                "updated_at": now,
            }
        )
    return {
        "version": DATA_VERSION,
        "categories": list(DEFAULT_CATEGORIES),
        "entries": entries,
    }


class SqlBookStore:
    """~/.niuma_workbench/config/sql_book.json 的读写与业务操作。"""

    def __init__(
        self,
        base_dir: Optional[Path] = None,
        path: Optional[Path] = None,
    ) -> None:
        if path is not None:
            self.path = Path(path)
        else:
            base = Path(base_dir) if base_dir is not None else config_dir()
            self.path = base / DATA_FILE_NAME
        self.data: Dict[str, Any] = self._load()

    # ------------------------------------------------------------------
    # 读写
    # ------------------------------------------------------------------
    def _load(self) -> Dict[str, Any]:
        if not self.path.exists():
            return _default_data()
        try:
            loaded = json.loads(self.path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            return _default_data()
        if not isinstance(loaded, dict):
            return _default_data()
        return normalize_data(loaded)

    def exists(self) -> bool:
        return self.path.exists()

    def save(self) -> None:
        _atomic_write_json(self.path, self.data)

    # ------------------------------------------------------------------
    # 分类
    # ------------------------------------------------------------------
    def categories(self) -> List[str]:
        return list(self.data["categories"])

    def count_by_category(self) -> Dict[str, int]:
        counts = {name: 0 for name in self.data["categories"]}
        for entry in self.data["entries"]:
            cat = entry["category"]
            counts[cat] = counts.get(cat, 0) + 1
        return counts

    def add_category(self, name: str) -> str:
        clean = str(name or "").strip()
        if not clean:
            raise ValueError("分类名称不能为空")
        if clean in self.data["categories"]:
            raise ValueError(f"分类「{clean}」已存在")
        self.data["categories"].append(clean)
        return clean

    def rename_category(self, old: str, new: str) -> str:
        old_clean = str(old or "").strip()
        new_clean = str(new or "").strip()
        if old_clean not in self.data["categories"]:
            raise ValueError(f"分类「{old_clean}」不存在")
        if not new_clean:
            raise ValueError("分类名称不能为空")
        if new_clean == old_clean:
            return old_clean
        if new_clean in self.data["categories"]:
            raise ValueError(f"分类「{new_clean}」已存在")
        index = self.data["categories"].index(old_clean)
        self.data["categories"][index] = new_clean
        for entry in self.data["entries"]:
            if entry["category"] == old_clean:
                entry["category"] = new_clean
        return new_clean

    def delete_category(self, name: str) -> int:
        """删除分类；分类下有 SQL 时移动到「未分类」，返回移动条数。"""
        clean = str(name or "").strip()
        if clean not in self.data["categories"]:
            raise ValueError(f"分类「{clean}」不存在")
        if len(self.data["categories"]) <= 1:
            raise ValueError("至少保留一个分类")
        affected = [
            entry for entry in self.data["entries"] if entry["category"] == clean
        ]
        if affected:
            if clean == UNCATEGORIZED:
                raise ValueError("「未分类」下还有 SQL，请先修改这些 SQL 的分类")
            if UNCATEGORIZED not in self.data["categories"]:
                self.data["categories"].append(UNCATEGORIZED)
            for entry in affected:
                entry["category"] = UNCATEGORIZED
        self.data["categories"].remove(clean)
        return len(affected)

    # ------------------------------------------------------------------
    # 条目
    # ------------------------------------------------------------------
    @staticmethod
    def _copy_entry(entry: Dict[str, Any]) -> Dict[str, Any]:
        copied = dict(entry)
        copied["tags"] = list(entry.get("tags") or [])
        return copied

    def entries(self) -> List[Dict[str, Any]]:
        return [self._copy_entry(entry) for entry in self.data["entries"]]

    def get_entry(self, entry_id: str) -> Optional[Dict[str, Any]]:
        for entry in self.data["entries"]:
            if entry["id"] == entry_id:
                return self._copy_entry(entry)
        return None

    def _ensure_category(self, category: str) -> str:
        clean = str(category or "").strip() or UNCATEGORIZED
        if clean not in self.data["categories"]:
            self.data["categories"].append(clean)
        return clean

    def create_entry(
        self,
        title: str,
        category: str,
        tags: Any = None,
        description: str = "",
        sql: str = "",
    ) -> Dict[str, Any]:
        clean_title = str(title or "").strip()
        clean_sql = str(sql or "")
        if not clean_title:
            raise ValueError("SQL 标题不能为空")
        if not clean_sql.strip():
            raise ValueError("SQL 内容不能为空")
        clean_cat = self._ensure_category(category)
        now = _now()
        entry = {
            "id": uuid.uuid4().hex,
            "title": clean_title,
            "category": clean_cat,
            "tags": normalize_tags(tags),
            "description": str(description or "").strip(),
            "sql": clean_sql,
            "created_at": now,
            "updated_at": now,
        }
        self.data["entries"].append(entry)
        return self._copy_entry(entry)

    def update_entry(
        self,
        entry_id: str,
        title: str,
        category: str,
        tags: Any = None,
        description: str = "",
        sql: str = "",
    ) -> Dict[str, Any]:
        target: Optional[Dict[str, Any]] = None
        for entry in self.data["entries"]:
            if entry["id"] == entry_id:
                target = entry
                break
        if target is None:
            raise KeyError(f"SQL 不存在：{entry_id}")

        clean_title = str(title or "").strip()
        clean_sql = str(sql or "")
        if not clean_title:
            raise ValueError("SQL 标题不能为空")
        if not clean_sql.strip():
            raise ValueError("SQL 内容不能为空")
        clean_cat = self._ensure_category(category)
        clean_tags = normalize_tags(tags)
        clean_desc = str(description or "").strip()

        changed = (
            target["title"] != clean_title
            or target["category"] != clean_cat
            or target["tags"] != clean_tags
            or target["description"] != clean_desc
            or target["sql"] != clean_sql
        )
        target["title"] = clean_title
        target["category"] = clean_cat
        target["tags"] = clean_tags
        target["description"] = clean_desc
        target["sql"] = clean_sql
        if changed:
            target["updated_at"] = _now()
        return self._copy_entry(target)

    def delete_entry(self, entry_id: str) -> bool:
        for index, entry in enumerate(self.data["entries"]):
            if entry["id"] == entry_id:
                del self.data["entries"][index]
                return True
        return False

    # ------------------------------------------------------------------
    # 筛选
    # ------------------------------------------------------------------
    def filter_entries(
        self,
        category: Optional[str] = None,
        keyword: str = "",
    ) -> List[Dict[str, Any]]:
        cat = str(category or "").strip()
        kw = str(keyword or "").strip().lower()
        result: List[Dict[str, Any]] = []
        for entry in self.data["entries"]:
            if cat and cat != ALL_CATEGORY and entry["category"] != cat:
                continue
            if kw:
                haystack = "\n".join(
                    [
                        entry["title"],
                        entry["category"],
                        entry["description"],
                        " ".join(entry["tags"]),
                        entry["sql"],
                    ]
                ).lower()
                if kw not in haystack:
                    continue
            result.append(self._copy_entry(entry))
        result.sort(key=lambda item: item["title"].lower())
        # 稳定排序：最近更新的排在前面
        result.sort(key=lambda item: item["updated_at"], reverse=True)
        return result

    # ------------------------------------------------------------------
    # 导入导出
    # ------------------------------------------------------------------
    def export_json(self, path: Path) -> int:
        payload = {
            "version": DATA_VERSION,
            "exported_at": _now(),
            "categories": self.categories(),
            "entries": self.entries(),
        }
        _atomic_write_json(Path(path), payload)
        return len(payload["entries"])

    def import_json(self, path: Path) -> Dict[str, int]:
        """合并导入：同 id 或同「标题+分类」视为同一条并覆盖，其余新增。"""
        try:
            raw = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as exc:
            raise ValueError(f"读取导入文件失败：{exc}") from exc
        if not isinstance(raw, dict) or not isinstance(raw.get("entries"), list):
            raise ValueError("导入文件格式不正确：缺少 entries 列表")

        incoming_data = normalize_data(raw)
        categories_added = 0
        for cat in incoming_data["categories"]:
            if cat not in self.data["categories"]:
                self.data["categories"].append(cat)
                categories_added += 1

        by_id = {entry["id"]: entry for entry in self.data["entries"]}
        by_key = {
            (entry["title"].strip().lower(), entry["category"]): entry
            for entry in self.data["entries"]
        }
        added = 0
        updated = 0
        for incoming in incoming_data["entries"]:
            target = by_id.get(incoming["id"])
            if target is None:
                target = by_key.get(
                    (incoming["title"].strip().lower(), incoming["category"])
                )
            if target is not None:
                target["title"] = incoming["title"]
                target["category"] = incoming["category"]
                target["tags"] = list(incoming["tags"])
                target["description"] = incoming["description"]
                target["sql"] = incoming["sql"]
                target["updated_at"] = incoming["updated_at"] or _now()
                updated += 1
                continue

            entry = dict(incoming)
            entry["tags"] = list(incoming["tags"])
            while entry["id"] in by_id:
                entry["id"] = uuid.uuid4().hex
            self.data["entries"].append(entry)
            by_id[entry["id"]] = entry
            by_key[(entry["title"].strip().lower(), entry["category"])] = entry
            added += 1

        return {
            "added": added,
            "updated": updated,
            "categories_added": categories_added,
        }
