"""GitLab 里程碑 Issue → 知识库表格行的映射。"""

from __future__ import annotations

from typing import Any, Dict, List, Tuple

from niuma.services.gitlab_client import add_issue


def build_issue_rows(raw_issues: List[Dict[str, Any]]) -> List[Tuple[str, ...]]:
    """按 (project_id, iid) 去重、按 iid 升序，生成 6 元组。

    只保留 Issue / 标题 / 状态 / 里程碑 / 负责人 / URL，不再包含
    类型、标签、来源。
    """
    records: Dict[tuple, Any] = {}
    for raw in raw_issues:
        add_issue(records, raw, "里程碑")

    rows: List[Tuple[str, ...]] = []
    for record in sorted(records.values(), key=lambda item: item.iid):
        rows.append(
            (
                str(record.iid),
                record.title,
                record.state,
                record.milestone,
                ", ".join(record.assignees),
                record.web_url,
            )
        )
    return rows
