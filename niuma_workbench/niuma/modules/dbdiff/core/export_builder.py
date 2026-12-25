"""导出顺序工具：外键拓扑排序、ACT 表分组与按外键顺序拼装 DML。"""

from __future__ import annotations

import heapq
from collections import deque
from typing import Dict, Iterable, List, Sequence, Set, Tuple

from niuma.modules.dbdiff.core.models import DataDiffResult


FKPair = Tuple[str, str]


def is_act_table(table_name: str) -> bool:
    """判断是否为 Activiti 流程表（ACT 开头，大小写不敏感）。"""
    return (table_name or "").strip().upper().startswith("ACT")


def order_tables_by_foreign_keys(
    tables: Sequence[str],
    foreign_keys: Iterable[FKPair],
) -> List[str]:
    """按外键依赖拓扑排序：父表在前，子表在后。

    返回传入表中的原始名称顺序；仅保留传入集合内部的外键边。
    出现循环依赖时，剩余表按名称排序追加。
    """
    name_map: Dict[str, str] = {}
    for name in tables:
        key = name.upper()
        name_map.setdefault(key, name)

    keys = set(name_map)
    parents: Dict[str, Set[str]] = {key: set() for key in keys}
    children: Dict[str, Set[str]] = {key: set() for key in keys}

    for child, parent in foreign_keys:
        child_key = str(child).upper()
        parent_key = str(parent).upper()
        if (
            child_key == parent_key
            or child_key not in keys
            or parent_key not in keys
        ):
            continue
        parents[child_key].add(parent_key)
        children[parent_key].add(child_key)

    indegree = {key: len(parents[key]) for key in keys}
    ready = [key for key, degree in indegree.items() if degree == 0]
    heapq.heapify(ready)
    ordered_keys: List[str] = []

    while ready:
        current = heapq.heappop(ready)
        ordered_keys.append(current)
        for child in sorted(children[current]):
            indegree[child] -= 1
            if indegree[child] == 0:
                heapq.heappush(ready, child)

    if len(ordered_keys) < len(keys):
        # 循环依赖：剩余节点按名称排序，尽量保证可重复执行
        remaining = sorted(keys - set(ordered_keys))
        ordered_keys.extend(remaining)

    return [name_map[key] for key in ordered_keys]


def split_act_export_groups(
    ordered_tables: Sequence[str],
    foreign_keys: Iterable[FKPair],
) -> Tuple[List[str], List[str], List[str]]:
    """把已拓扑排序的表拆成 (ACT 文件之前, ACT 表, ACT 文件之后)。

    ACT 表的非 ACT 后代必须排在 ACT 合并文件之后，避免子表 DML 先于父表。
    """
    upper_names = {name.upper(): name for name in ordered_tables}
    act_keys = {key for key in upper_names if is_act_table(key)}
    if not act_keys:
        return list(ordered_tables), [], []

    children: Dict[str, Set[str]] = {key: set() for key in upper_names}
    for child, parent in foreign_keys:
        child_key = str(child).upper()
        parent_key = str(parent).upper()
        if child_key in upper_names and parent_key in upper_names:
            if child_key != parent_key:
                children[parent_key].add(child_key)

    descendants: Set[str] = set()
    queue = deque(act_keys)
    while queue:
        current = queue.popleft()
        for child in children.get(current, set()):
            if child in act_keys or child in descendants:
                continue
            descendants.add(child)
            queue.append(child)

    before = [
        name
        for name in ordered_tables
        if name.upper() not in act_keys and name.upper() not in descendants
    ]
    act_tables = [name for name in ordered_tables if name.upper() in act_keys]
    after = [name for name in ordered_tables if name.upper() in descendants]
    return before, act_tables, after


def build_fk_ordered_dml_script(
    results: Dict[str, DataDiffResult],
    ordered_tables: Sequence[str],
    title: str = "",
    include_commit: bool = True,
) -> str:
    """按外键顺序拼装 DML：INSERT/UPDATE 父表优先，DELETE 子表优先。

    ``results`` 的键可以是任意大小写；按表名大写匹配。
    """
    lookup = {name.upper(): result for name, result in results.items()}
    lines: List[str] = []
    if title:
        lines.append(f"-- {title}")

    warning_lines: List[str] = []
    for table in ordered_tables:
        result = lookup.get(table.upper())
        if not result:
            continue
        for warning in result.warnings:
            warning_lines.append(f"-- 警告[表 {table}]: {warning}")
        if result.chunked_count:
            warning_lines.append(
                f"-- 提示[表 {table}]: {result.chunked_count} 行大 BLOB "
                "使用 PL/SQL 分块导出（DBMS_LOB.WRITEAPPEND）"
            )
    if any(result.chunked_count for result in lookup.values()):
        warning_lines.append(
            "-- 说明: 大 BLOB 分块写入依赖 DBMS_LOB 系统包；若提示包不存在，"
            "请由 DBA 执行 SP_CREATE_SYSTEM_PACKAGES(1,'DBMS_LOB');"
        )
        warning_lines.append(
            "-- 说明: 本文件包含 PL/SQL 匿名块，请使用 disql / DM 管理工具 / "
            "DBeaver 等支持 END; / 的工具执行，不要按分号硬切。"
        )
    if warning_lines:
        lines.append("-- ================ 警告 / 提示 =================")
        lines.extend(warning_lines)
        lines.append("")

    has_sql = False

    def append_section(
        header: str,
        tables: Sequence[str],
        attr: str,
        reverse: bool,
    ) -> None:
        nonlocal has_sql
        rows: List[str] = []
        iterable = list(reversed(tables)) if reverse else list(tables)
        for table in iterable:
            result = lookup.get(table.upper())
            if not result:
                continue
            statements = getattr(result, attr)
            if not statements:
                continue
            rows.append(
                f"-- 表 {table} "
                f"(+{result.insert_count} ~{result.update_count} -{result.delete_count})"
            )
            rows.extend(statements)
        if rows:
            has_sql = True
            lines.append(f"-- ================= {header} =================")
            lines.extend(rows)
            lines.append("")

    append_section("INSERT（父表优先）", ordered_tables, "insert_sqls", False)
    append_section("UPDATE（父表优先）", ordered_tables, "update_sqls", False)
    append_section("DELETE（子表优先）", ordered_tables, "delete_sqls", True)

    if has_sql and include_commit:
        lines.append("COMMIT;")
    return "\n".join(lines)
