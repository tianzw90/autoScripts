"""Confluence 页面树构建与筛选（纯函数，便于单元测试）。"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Tuple


@dataclass
class PageNode:
    page: Dict[str, Any]
    children: List["PageNode"] = field(default_factory=list)


def page_id(page: Dict[str, Any]) -> str:
    return str(page.get("id") or "")


def page_title(page: Dict[str, Any]) -> str:
    return str(page.get("title") or "").strip()


def _sort_key(page: Dict[str, Any]) -> str:
    return str(page.get("title") or "")


def index_pages(
    pages: Iterable[Dict[str, Any]],
) -> Tuple[
    Dict[str, Dict[str, Any]],
    Dict[str, List[Dict[str, Any]]],
    List[Dict[str, Any]],
]:
    """按 ancestors 最后一项建立父子关系，返回 (id 索引, 子页面, 根页面)。"""
    page_by_id: Dict[str, Dict[str, Any]] = {}
    for page in pages:
        pid = page_id(page)
        if pid:
            page_by_id[pid] = page

    children: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    roots: List[Dict[str, Any]] = []
    for pid, page in page_by_id.items():
        ancestors = page.get("ancestors") or []
        parent_id = ""
        if ancestors:
            last = ancestors[-1] or {}
            parent_id = str(last.get("id") or "")
        if parent_id and parent_id in page_by_id:
            children[parent_id].append(page)
        else:
            roots.append(page)
    return page_by_id, children, roots


def compute_keep_ids(
    pages: Iterable[Dict[str, Any]], query: str
) -> Optional[set[str]]:
    """筛选命中的页面 + 其全部祖先；空查询返回 None（不过滤）。"""
    keyword = (query or "").strip().lower()
    if not keyword:
        return None
    keep: set[str] = set()
    for page in pages:
        pid = page_id(page)
        if not pid:
            continue
        if keyword in str(page.get("title") or "").lower():
            keep.add(pid)
            for ancestor in page.get("ancestors") or []:
                aid = str((ancestor or {}).get("id") or "")
                if aid:
                    keep.add(aid)
    return keep


def build_forest(
    pages: Iterable[Dict[str, Any]], query: str = ""
) -> List[PageNode]:
    """构建可按关键字筛选的页面森林，根/子均按标题升序。"""
    page_by_id, children, roots = index_pages(pages)
    keep = compute_keep_ids(page_by_id.values(), query)

    def build(page: Dict[str, Any]) -> PageNode:
        node = PageNode(page=page)
        for child in sorted(children.get(page_id(page), []), key=_sort_key):
            cid = page_id(child)
            if keep is not None and cid not in keep:
                continue
            node.children.append(build(child))
        return node

    forest: List[PageNode] = []
    for root in sorted(roots, key=_sort_key):
        rid = page_id(root)
        if keep is not None and rid not in keep:
            continue
        forest.append(build(root))
    return forest
