"""Issue 模块纯业务服务：项目过滤、版本构建、报告生成与知识库表格。"""

from __future__ import annotations

import re
from datetime import datetime
from html import escape
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from niuma.services.gitlab_client import (
    MILESTONE_STATE_LABELS,
    GitLabClient,
    IssueRecord,
    ProjectResult,
    VersionReport,
    add_issue,
    milestone_version_date,
    render_report,
)


def sanitize_filename(text: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\s]+', "_", str(text)).strip("._")
    return (cleaned or "report")[:80]


def filter_issue_projects(projects: List[Dict[str, Any]]) -> List[str]:
    """只保留路径为 i 或以 /i 结尾的项目，去重后排序。"""
    paths: List[str] = []
    for item in projects:
        path = str(item.get("path_with_namespace") or "")
        if path == "i" or path.endswith("/i"):
            paths.append(path)
    return sorted(set(paths))


def filter_project_paths(all_paths: List[str], query: str) -> List[str]:
    keyword = (query or "").strip().lower()
    if not keyword:
        return list(all_paths)
    return [path for path in all_paths if keyword in path.lower()]


def milestone_fields(milestone: Dict[str, Any]) -> Tuple[str, str]:
    version_date = milestone_version_date(milestone)
    date_text = version_date.strftime("%Y-%m-%d") if version_date else "—"
    raw_state = str(milestone.get("state") or "")
    state_text = MILESTONE_STATE_LABELS.get(raw_state, raw_state)
    return date_text, state_text


def build_version_from_milestone(
    milestone: Dict[str, Any],
    issues: Dict[Tuple[int, int], IssueRecord],
) -> VersionReport:
    date_text, state_text = milestone_fields(milestone)
    return VersionReport(
        name=str(milestone.get("title") or ""),
        date_text=date_text,
        date_label="版本日期",
        state=state_text,
        url=str(milestone.get("web_url") or ""),
        issues=dict(issues),
    )


def generate_single_version_report(
    project: str,
    milestone: Dict[str, Any],
    output_dir: Path,
    client: GitLabClient,
) -> Tuple[VersionReport, Path]:
    """读取单个里程碑 Issue、渲染 Markdown 并写文件。"""
    milestone_id = int(milestone.get("id") or 0)
    if milestone_id <= 0:
        raise ValueError("该版本缺少里程碑 ID，无法读取 Issue。")

    raw_issues = client.get_milestone_issues(project, milestone_id)
    issues: Dict[Tuple[int, int], IssueRecord] = {}
    for raw in raw_issues:
        add_issue(issues, raw, "里程碑")

    version = build_version_from_milestone(milestone, issues)
    report = render_report(
        [ProjectResult(path=project, branch="", versions=[version])],
        datetime.now().astimezone(),
        "milestone",
    )

    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = (
        f"{sanitize_filename(project)}_{sanitize_filename(version.name)}_"
        f"{stamp}.md"
    )
    path = out_dir / filename
    path.write_text(report, encoding="utf-8")
    return version, path


def build_confluence_table(version: VersionReport) -> Tuple[str, str]:
    """把当前版本的 Issue 表转成知识库可识别的 HTML 表格 + 纯文本兜底。"""
    headers = ["Issue", "标题", "状态", "里程碑", "负责人"]
    th_style = (
        "background:#04295C;color:#FFF3C4;padding:8px 10px;"
        "border:1px solid #1B4C7E;text-align:left;font-weight:600;"
    )
    td_style = (
        "padding:7px 10px;border:1px solid #C9D8E8;"
        "vertical-align:top;"
    )
    alt_style = (
        "padding:7px 10px;border:1px solid #C9D8E8;"
        "vertical-align:top;background:#F2F7FC;"
    )

    def plain(value: Any) -> str:
        text = "" if value is None else str(value)
        return text.replace("\t", " ").replace("\r", " ").replace("\n", " ")

    rows_html: List[str] = []
    plain_lines = ["\t".join(headers)]
    for index, issue in enumerate(
        sorted(version.issues.values(), key=lambda item: item.iid)
    ):
        if issue.web_url:
            link = (
                f'<a href="{escape(issue.web_url, quote=True)}" '
                f'style="color:#067BD3;text-decoration:none;">#{issue.iid}</a>'
            )
        else:
            link = f"#{issue.iid}"
        assignees = ", ".join(issue.assignees)
        values = [
            link,
            escape(issue.title),
            escape(issue.state),
            escape(issue.milestone),
            escape(assignees),
        ]
        style = alt_style if index % 2 else td_style
        rows_html.append(
            "<tr>"
            + "".join(f'<td style="{style}">{value}</td>' for value in values)
            + "</tr>"
        )
        plain_lines.append(
            "\t".join(
                [
                    f"#{issue.iid}",
                    plain(issue.title),
                    plain(issue.state),
                    plain(issue.milestone),
                    plain(assignees),
                ]
            )
        )

    if not rows_html:
        rows_html.append(
            f'<tr><td colspan="5" style="{td_style}">'
            "该版本没有关联 Issue。</td></tr>"
        )
        plain_lines.append("该版本没有关联 Issue。")

    table = (
        '<table style="border-collapse:collapse;width:100%;'
        "font-family:'Microsoft YaHei UI','Microsoft YaHei',Arial,sans-serif;"
        'font-size:13px;color:#0A2240;">'
        "<thead><tr>"
        + "".join(f'<th style="{th_style}">{header}</th>' for header in headers)
        + "</tr></thead><tbody>"
        + "".join(rows_html)
        + "</tbody></table>"
    )
    return table, "\n".join(plain_lines)
