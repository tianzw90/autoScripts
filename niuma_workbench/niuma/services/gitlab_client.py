#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""GitLab 版本 Issue 汇总工具。

关联口径：
- 按 tag 的提交时间把版本排成时间线；
- 合并到目标分支、merged_at 落在某个 tag 区间内的 MR，其 closing issues 归入该版本；
- 如果 tag 配置了 GitLab Release，Release 描述里引用的 Issue / MR 会补充进该版本。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from bisect import bisect_left
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

import requests

DEFAULT_GITLAB_URL = "https://gitlab.com"
DEFAULT_PER_PAGE = 100
TOKEN_ENV_NAMES = ("GITLAB_TOKEN", "GITLAB_PRIVATE_TOKEN")

# 只匹配“裸引用”，跳过 group/project#123、group/project!123 这类跨项目全引用
ISSUE_REF_RE = re.compile(r"(?<![\w/.-])#(\d+)(?!\w)")
MR_REF_RE = re.compile(r"(?<![\w/.-])!(\d+)(?!\w)")


class GitLabError(RuntimeError):
    def __init__(self, message: str, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


def parse_dt(value: Any) -> datetime | None:
    """解析 GitLab 时间字符串，统一返回 UTC aware datetime。"""
    if not value:
        return None
    text = str(value).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    # Python 3.10 的 fromisoformat 最多只接受 6 位小数，GitLab 个别版本会给 9 位
    text = re.sub(r"(\.\d{6})\d+", r"\1", text)
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def format_local(dt: datetime | None) -> str:
    if dt is None:
        return "—"
    return dt.astimezone().strftime("%Y-%m-%d %H:%M")


def md_cell(value: Any) -> str:
    text = "" if value is None else str(value)
    return text.replace("|", "\\|").replace("\r", " ").replace("\n", " ").strip()


def project_path(project: str) -> str:
    return quote(str(project), safe="")


class GitLabClient:
    def __init__(self, base_url: str, token: str, timeout: int = 30, verify: bool = True):
        self.api = base_url.rstrip("/") + "/api/v4"
        self.timeout = timeout
        self.verify = verify
        self.session = requests.Session()
        self.session.headers.update({
            "PRIVATE-TOKEN": token,
            "User-Agent": "git-release-issue-tracker/1.0",
        })
        self._closing_cache: dict[tuple[str, int], list[dict[str, Any]]] = {}
        self._issue_cache: dict[tuple[str, int], dict[str, Any]] = {}

    # ---------------- HTTP ----------------
    def _request(self, path: str, params: dict[str, Any] | None = None) -> requests.Response:
        url = self.api + path
        last_error: Exception | None = None
        for attempt in range(4):
            try:
                resp = self.session.get(url, params=params, timeout=self.timeout, verify=self.verify)
            except requests.RequestException as exc:
                last_error = exc
                if attempt == 3:
                    break
                time.sleep(min(2 ** attempt, 10))
                continue

            if resp.status_code == 429 or 500 <= resp.status_code < 600:
                if attempt < 3:
                    retry_after = resp.headers.get("Retry-After")
                    try:
                        delay = float(retry_after) if retry_after else 2 ** attempt
                    except ValueError:
                        delay = 2 ** attempt
                    time.sleep(min(delay, 30))
                    continue

            if resp.status_code >= 400:
                raise GitLabError(
                    f"HTTP {resp.status_code} for {path}: {resp.text[:300]}",
                    status_code=resp.status_code,
                )
            return resp

        raise GitLabError(f"Request failed for {path}: {last_error}")

    def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        resp = self._request(path, params)
        try:
            return resp.json()
        except ValueError as exc:
            raise GitLabError(f"Invalid JSON from {path}: {exc}") from exc

    def _get_all(self, path: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        page = 1
        results: list[dict[str, Any]] = []
        while True:
            query = dict(params or {}, per_page=DEFAULT_PER_PAGE, page=page)
            resp = self._request(path, query)
            try:
                data = resp.json()
            except ValueError as exc:
                raise GitLabError(f"Invalid JSON from {path}: {exc}") from exc
            if not isinstance(data, list):
                raise GitLabError(f"Unexpected response from {path}: expected a list")
            results.extend(data)

            next_page = (resp.headers.get("X-Next-Page") or "").strip()
            if next_page:
                try:
                    page = int(next_page)
                except ValueError:
                    page += 1
            elif len(data) >= DEFAULT_PER_PAGE:
                page += 1
            else:
                break
        return results

    # ---------------- API ----------------
    def get_project(self, project: str) -> dict[str, Any]:
        return self._get(f"/projects/{project_path(project)}")

    def get_current_user(self) -> dict[str, Any]:
        return self._get("/user")

    def find_projects(self, query: str = "") -> list[dict[str, Any]]:
        """查询当前用户可见的项目；query 为空时返回我参与的项目。"""
        params: dict[str, Any] = {
            "simple": "true",
            "per_page": DEFAULT_PER_PAGE,
            "order_by": "last_activity_at",
            "sort": "desc",
        }
        query = query.strip()
        if query:
            params["search"] = query
        else:
            params["membership"] = "true"
        return self._get_all("/projects", params)

    def get_tags(self, project: str) -> list[dict[str, Any]]:
        return self._get_all(f"/projects/{project_path(project)}/repository/tags")

    def get_branches(self, project: str) -> list[dict[str, Any]]:
        return self._get_all(
            f"/projects/{project_path(project)}/repository/branches"
        )

    def get_group_projects(self, group: str) -> list[dict[str, Any]]:
        """查询分组（含子分组）下的全部项目。"""
        return self._get_all(
            f"/groups/{quote(str(group).strip('/'), safe='')}/projects",
            {"include_subgroups": "true", "with_shared": "false"},
        )

    def get_branch(self, project: str, branch: str) -> dict[str, Any] | None:
        """查询单个分支；不存在返回 None。"""
        try:
            return self._get(
                f"/projects/{project_path(project)}/repository/branches/"
                f"{quote(str(branch), safe='')}"
            )
        except GitLabError as exc:
            if exc.status_code == 404:
                return None
            raise

    def get_branch_commits(
        self,
        project: str,
        branch: str,
        since: str | None = None,
        until: str | None = None,
    ) -> list[dict[str, Any]]:
        """查询指定分支的提交记录，可按时间范围过滤。"""
        params: dict[str, Any] = {"ref_name": branch}
        if since:
            params["since"] = since
        if until:
            params["until"] = until
        return self._get_all(
            f"/projects/{project_path(project)}/repository/commits",
            params,
        )

    def get_releases(self, project: str) -> list[dict[str, Any]]:
        return self._get_all(f"/projects/{project_path(project)}/releases")

    def get_milestones(self, project: str) -> list[dict[str, Any]]:
        return self._get_all(f"/projects/{project_path(project)}/milestones")

    def get_milestone_issues(self, project: str, milestone_id: int) -> list[dict[str, Any]]:
        return self._get_all(
            f"/projects/{project_path(project)}/milestones/{int(milestone_id)}/issues",
            {"state": "all", "scope": "all"},
        )

    def get_merged_mrs(self, project: str, branch: str) -> list[dict[str, Any]]:
        return self._get_all(
            f"/projects/{project_path(project)}/merge_requests",
            {"state": "merged", "target_branch": branch, "scope": "all"},
        )

    def get_closing_issues(self, project: str, mr_iid: int) -> list[dict[str, Any]]:
        key = (str(project), int(mr_iid))
        if key not in self._closing_cache:
            self._closing_cache[key] = self._get(
                f"/projects/{project_path(project)}/merge_requests/{int(mr_iid)}/closing_issues"
            )
        return self._closing_cache[key]

    def get_issue(self, project: str, issue_iid: int) -> dict[str, Any] | None:
        key = (str(project), int(issue_iid))
        if key in self._issue_cache:
            return self._issue_cache[key]
        try:
            issue = self._get(f"/projects/{project_path(project)}/issues/{int(issue_iid)}")
        except GitLabError as exc:
            if exc.status_code == 404:
                return None
            raise
        self._issue_cache[key] = issue
        return issue


# ---------------------------------------------------------------------------
# 数据结构
# ---------------------------------------------------------------------------
@dataclass
class TagInfo:
    name: str
    date: datetime


@dataclass
class IssueRecord:
    project_id: int
    iid: int
    title: str
    web_url: str
    state: str
    issue_type: str
    labels: list[str] = field(default_factory=list)
    milestone: str = ""
    assignees: list[str] = field(default_factory=list)
    sources: set[str] = field(default_factory=set)

    @property
    def key(self) -> tuple[int, int]:
        return self.project_id, self.iid


@dataclass
class VersionReport:
    name: str
    date_text: str = "—"
    date_label: str = "提交时间"
    state: str = ""
    url: str = ""
    subtitle: str = ""
    unreleased: bool = False
    release_description: str = ""
    issues: dict[tuple[int, int], IssueRecord] = field(default_factory=dict)


@dataclass
class ProjectResult:
    path: str
    branch: str
    versions: list[VersionReport]


def issue_to_record(raw: dict[str, Any]) -> IssueRecord:
    labels: list[str] = []
    for label in raw.get("labels") or []:
        if isinstance(label, dict):
            name = label.get("name") or label.get("title")
            if name:
                labels.append(str(name))
        elif label:
            labels.append(str(label))

    assignees: list[str] = []
    for person in raw.get("assignees") or []:
        if isinstance(person, dict):
            name = person.get("name") or person.get("username")
            if name:
                assignees.append(str(name))

    milestone = raw.get("milestone")
    if isinstance(milestone, dict):
        milestone_title = str(milestone.get("title") or "")
    elif isinstance(milestone, str):
        milestone_title = milestone
    else:
        milestone_title = ""

    return IssueRecord(
        project_id=int(raw.get("project_id") or 0),
        iid=int(raw.get("iid") or 0),
        title=str(raw.get("title") or "").strip(),
        web_url=str(raw.get("web_url") or ""),
        state=str(raw.get("state") or ""),
        issue_type=str(raw.get("issue_type") or "issue"),
        labels=labels,
        milestone=milestone_title,
        assignees=assignees,
    )


def add_issue(target: dict[tuple[int, int], IssueRecord], raw: dict[str, Any], source: str) -> None:
    record = issue_to_record(raw)
    if not record.iid:
        return
    existing = target.get(record.key)
    if existing is None:
        record.sources.add(source)
        target[record.key] = record
        return
    existing.sources.add(source)
    if not existing.title and record.title:
        existing.title = record.title
    if not existing.web_url and record.web_url:
        existing.web_url = record.web_url
    if not existing.state and record.state:
        existing.state = record.state
    if not existing.labels and record.labels:
        existing.labels = record.labels
    if not existing.milestone and record.milestone:
        existing.milestone = record.milestone
    if not existing.assignees and record.assignees:
        existing.assignees = record.assignees


def tag_commit_date(tag: dict[str, Any]) -> datetime | None:
    commit = tag.get("commit") or {}
    return parse_dt(
        commit.get("committed_date")
        or commit.get("created_at")
        or tag.get("created_at")
    )


def fetch_closing_issues(
    client: GitLabClient, project: str, mr_iid: int, log
) -> list[dict[str, Any]]:
    try:
        return client.get_closing_issues(project, mr_iid)
    except GitLabError as exc:
        if exc.status_code == 404:
            log(f"  WARN MR !{mr_iid} not found, skipped")
            return []
        raise


MILESTONE_STATE_LABELS = {"active": "进行中", "closed": "已关闭"}


def natural_key(text: str) -> list[tuple[int, Any]]:
    parts = re.split(r"(\d+)", text)
    return [
        (1, int(part)) if part.isdigit() else (0, part.lower())
        for part in parts
    ]


def safe_date(year: int, month: int, day: int) -> datetime | None:
    try:
        return datetime(year, month, day, tzinfo=timezone.utc)
    except ValueError:
        return None


def end_of_month(year: int, month: int) -> datetime | None:
    if not 1 <= month <= 12:
        return None
    if month == 12:
        return datetime(year, 12, 31, tzinfo=timezone.utc)
    return datetime(year, month + 1, 1, tzinfo=timezone.utc) - timedelta(days=1)


def infer_year(reference: datetime | None, month: int, day: int | None = None) -> int:
    """标题里只有月/日时，参考里程碑创建年份推断年份。"""
    if reference is None:
        reference = datetime.now(timezone.utc)
    year = reference.year
    candidate = safe_date(year, month, day) if day is not None else end_of_month(year, month)
    if candidate is None:
        return year
    if candidate < reference - timedelta(days=120):
        year += 1
    elif candidate > reference + timedelta(days=120):
        year -= 1
    return year


def milestone_version_date(milestone: dict[str, Any]) -> datetime | None:
    """版本日期：优先 due_date，其次从标题解析（如“2026年12月17日版本”）。"""
    due = parse_dt(milestone.get("due_date"))
    if due is not None:
        return due

    title = str(milestone.get("title") or "")
    reference = (
        parse_dt(milestone.get("created_at"))
        or parse_dt(milestone.get("updated_at"))
    )

    match = re.search(r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日", title)
    if match:
        return safe_date(int(match.group(1)), int(match.group(2)), int(match.group(3)))

    match = re.search(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})", title)
    if match:
        return safe_date(int(match.group(1)), int(match.group(2)), int(match.group(3)))

    # 形如“2025年11月20版本”：有日但没写“日”字
    match = re.search(r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})(?!\d)", title)
    if match:
        return safe_date(int(match.group(1)), int(match.group(2)), int(match.group(3)))

    match = re.search(r"(\d{4})\s*年\s*(\d{1,2})\s*月", title)
    if match:
        return end_of_month(int(match.group(1)), int(match.group(2)))

    match = re.search(r"(\d{4})[-/](\d{1,2})(?![-/\d])", title)
    if match:
        return end_of_month(int(match.group(1)), int(match.group(2)))

    match = re.search(r"(?<!\d)(\d{1,2})\s*月\s*(\d{1,2})\s*日", title)
    if match:
        month, day = int(match.group(1)), int(match.group(2))
        return safe_date(infer_year(reference, month, day), month, day)

    match = re.search(r"(?<!\d)(\d{1,2})\s*月底", title)
    if match:
        month = int(match.group(1))
        return end_of_month(infer_year(reference, month), month)

    match = re.search(r"(?<!\d)(\d{1,2})\s*月(?!\d)", title)
    if match:
        month = int(match.group(1))
        return end_of_month(infer_year(reference, month), month)

    return None


def milestone_display_order(milestones: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """有版本日期的按日期倒序（新版本在前），没有日期的排在最后。"""
    dated: list[tuple[datetime, dict[str, Any]]] = []
    undated: list[dict[str, Any]] = []
    for milestone in milestones:
        version_date = milestone_version_date(milestone)
        if version_date is not None:
            dated.append((version_date, milestone))
        else:
            undated.append(milestone)

    dated.sort(
        key=lambda item: (
            item[0],
            natural_key(str(item[1].get("title") or "")),
        ),
        reverse=True,
    )
    undated.sort(
        key=lambda item: natural_key(str(item.get("title") or "")),
        reverse=True,
    )
    return [milestone for _, milestone in dated] + undated


# ---------------------------------------------------------------------------
# 数据采集
# ---------------------------------------------------------------------------
def collect_project_tags(
    client: GitLabClient,
    project_cfg: dict[str, Any],
    include_unreleased: bool,
    log,
) -> ProjectResult:
    project = project_cfg["project"]
    info = client.get_project(project)
    display_path = str(info.get("path_with_namespace") or project)
    branch = str(project_cfg.get("branch") or info.get("default_branch") or "main")
    log(f"Project {display_path} (branch {branch})")

    tags: list[TagInfo] = []
    for raw in client.get_tags(project):
        name = raw.get("name")
        if not name:
            continue
        dt = tag_commit_date(raw)
        if dt is None:
            log(f"  WARN tag {name} has no commit date, skipped")
            continue
        tags.append(TagInfo(name=str(name), date=dt))
    tags.sort(key=lambda item: (item.date, item.name))
    log(f"  tags: {len(tags)}")
    if not tags:
        log("  no tags found, skipped MR scan")
        return ProjectResult(path=display_path, branch=branch, versions=[])

    # Release 说明里的 URL 只解析当前项目，避免把跨项目 Issue 误认成当前项目的 Issue
    escaped_path = re.escape(display_path)
    issue_url_re = re.compile(rf"/{escaped_path}/(?:-/)?issues/(\d+)")
    mr_url_re = re.compile(rf"/{escaped_path}/(?:-/)?merge_requests/(\d+)")

    release_map: dict[str, dict[str, Any]] = {}
    for raw in client.get_releases(project):
        tag_name = raw.get("tag_name")
        if tag_name:
            release_map[str(tag_name)] = raw
    log(f"  releases: {len(release_map)}")

    versions = [
        VersionReport(
            name=tag.name,
            date_text=format_local(tag.date),
            date_label="提交时间",
            subtitle=str((release_map.get(tag.name) or {}).get("name") or ""),
            release_description=str((release_map.get(tag.name) or {}).get("description") or ""),
        )
        for tag in tags
    ]
    by_tag = {version.name: version for version in versions}
    unreleased = (
        VersionReport(name=tags[-1].name, unreleased=True)
        if include_unreleased and tags
        else None
    )

    mrs = client.get_merged_mrs(project, branch)
    log(f"  merged MRs: {len(mrs)}")
    tag_dates = [tag.date for tag in tags]
    assigned = 0
    for index, mr in enumerate(mrs, 1):
        merged_at = parse_dt(mr.get("merged_at"))
        if merged_at is None or not tag_dates:
            continue
        target_index = bisect_left(tag_dates, merged_at)
        if target_index < len(versions):
            target = versions[target_index]
        elif unreleased is not None:
            target = unreleased
        else:
            continue

        mr_iid = int(mr.get("iid") or 0)
        if not mr_iid:
            continue
        assigned += 1
        for issue in fetch_closing_issues(client, project, mr_iid, log):
            add_issue(target.issues, issue, f"!{mr_iid}")

        if index % 25 == 0 or index == len(mrs):
            log(f"  processing MRs: {index}/{len(mrs)}")
    log(f"  MRs assigned to versions: {assigned}")

    # Release 描述中的引用作为补充
    for tag in tags:
        version = by_tag[tag.name]
        description = version.release_description
        if not description:
            continue

        mr_refs = {int(item) for item in MR_REF_RE.findall(description)}
        mr_refs |= {int(item) for item in mr_url_re.findall(description)}
        issue_refs = {int(item) for item in ISSUE_REF_RE.findall(description)}
        issue_refs |= {int(item) for item in issue_url_re.findall(description)}

        for mr_iid in sorted(mr_refs):
            for issue in fetch_closing_issues(client, project, mr_iid, log):
                add_issue(version.issues, issue, "发布说明")
        for issue_iid in sorted(issue_refs):
            raw = client.get_issue(project, issue_iid)
            if raw is None:
                log(f"  WARN release {tag.name}: issue #{issue_iid} not found")
                continue
            add_issue(version.issues, raw, "发布说明")

    if unreleased is not None:
        versions.append(unreleased)
    return ProjectResult(
        path=display_path,
        branch=branch,
        versions=list(reversed(versions)),
    )


def collect_project_milestones(
    client: GitLabClient,
    project_cfg: dict[str, Any],
    milestone_state: str,
    log,
) -> ProjectResult:
    project = project_cfg["project"]
    info = client.get_project(project)
    display_path = str(info.get("path_with_namespace") or project)
    log(f"Project {display_path} (milestones)")

    milestones = client.get_milestones(project)
    if milestone_state != "all":
        milestones = [
            item for item in milestones
            if str(item.get("state") or "") == milestone_state
        ]
    milestones = milestone_display_order(milestones)
    log(f"  milestones: {len(milestones)}")

    versions: list[VersionReport] = []
    for milestone in milestones:
        milestone_id = int(milestone.get("id") or 0)
        title = str(milestone.get("title") or f"Milestone {milestone_id}")
        raw_state = str(milestone.get("state") or "")
        issues: dict[tuple[int, int], IssueRecord] = {}
        if milestone_id:
            for raw in client.get_milestone_issues(project, milestone_id):
                add_issue(issues, raw, "里程碑")
        version_date = milestone_version_date(milestone)
        versions.append(
            VersionReport(
                name=title,
                date_text=version_date.strftime("%Y-%m-%d") if version_date else "—",
                date_label="版本日期",
                state=MILESTONE_STATE_LABELS.get(raw_state, raw_state),
                url=str(milestone.get("web_url") or ""),
                issues=issues,
            )
        )
        log(f"  milestone {title}: {len(issues)} issues")

    return ProjectResult(path=display_path, branch="", versions=versions)


# ---------------------------------------------------------------------------
# Markdown
# ---------------------------------------------------------------------------
def issue_row(issue: IssueRecord) -> str:
    link = f"[#{issue.iid}]({issue.web_url})" if issue.web_url else f"#{issue.iid}"
    labels = ", ".join(issue.labels)
    if len(issue.labels) > 6:
        labels = ", ".join(issue.labels[:6]) + f" (+{len(issue.labels) - 6})"
    cells = [
        link,
        issue.title,
        issue.state,
        issue.issue_type,
        labels,
        issue.milestone,
        ", ".join(issue.assignees),
        ", ".join(sorted(issue.sources)),
    ]
    return "| " + " | ".join(md_cell(cell) for cell in cells) + " |"


def render_report(
    results: list[ProjectResult],
    generated_at: datetime,
    group_by: str,
) -> str:
    if group_by == "milestone":
        grouping = "里程碑"
        note = (
            "> 口径：按 GitLab Milestone 汇总，"
            "Issue 直接取里程碑下分配的 Issue（含未关闭）。"
            "版本日期优先取截止日期，缺失时从里程碑标题解析。"
        )
    else:
        grouping = "Git 标签"
        note = (
            "> 口径：按 tag 提交时间划分版本区间，汇总合并到目标分支的 MR 所关闭的 Issue；"
            "GitLab Release 描述中引用的 Issue / MR 也会补充进来。"
        )

    lines: list[str] = [
        "# GitLab 版本 Issue 汇总",
        "",
        f"- 生成时间：{generated_at.strftime('%Y-%m-%d %H:%M:%S')}",
        f"- 项目数：{len(results)}",
        f"- 分组方式：{grouping}",
        "",
        note,
        "",
    ]

    for result in results:
        lines += [f"## 项目：`{result.path}`", ""]
        if result.branch:
            lines.append(f"- 分支：`{result.branch}`")
        lines += [
            f"- 版本数：{len([item for item in result.versions if not item.unreleased])}",
            "",
            "### 版本总览",
            "",
            "| 版本 | 时间 | 状态 | Issue 数 | 已关闭 | 未关闭 |",
            "|---|---|---|---:|---:|---:|",
        ]

        for version in result.versions:
            label = (
                f"未发布（{version.name} 之后）"
                if version.unreleased
                else version.name
            )
            total = len(version.issues)
            closed = sum(1 for issue in version.issues.values() if issue.state == "closed")
            lines.append(
                f"| {md_cell(label)} | {md_cell(version.date_text)} | "
                f"{md_cell(version.state or '—')} | "
                f"{total} | {closed} | {total - closed} |"
            )
        lines.append("")

        for version in result.versions:
            if version.unreleased:
                heading = f"### 未发布（{version.name} 之后）"
            else:
                heading = (
                    f"### [{version.name}]({version.url})"
                    if version.url
                    else f"### {version.name}"
                )
                if version.subtitle and version.subtitle not in (version.name, ""):
                    heading += f" — {version.subtitle}"

            meta = f"{version.date_label}：{version.date_text}"
            if version.state:
                meta += f"，状态：{version.state}"
            lines += [heading, "", meta, ""]

            if not version.issues:
                lines += ["_该版本未关联 Issue。_", ""]
                continue

            lines += [
                "| Issue | 标题 | 状态 | 类型 | 标签 | 里程碑 | 负责人 | 来源 |",
                "|---|---|---|---|---|---|---|---|",
            ]
            for issue in sorted(version.issues.values(), key=lambda item: item.iid):
                lines.append(issue_row(issue))
            lines.append("")

    return "\n".join(lines).rstrip() + "\n"


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def load_config(path: str | None) -> tuple[dict[str, Any], Path | None]:
    if path is None:
        default = Path(__file__).resolve().with_name("config.json")
        if not default.exists():
            return {}, None
        path = str(default)

    config_path = Path(path).expanduser()
    if not config_path.exists():
        raise SystemExit(f"Config file not found: {config_path}")
    with config_path.open("r", encoding="utf-8-sig") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise SystemExit(f"Config file must be a JSON object: {config_path}")
    return data, config_path.resolve().parent


def normalize_projects(raw: Any, default_branch: str | None) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        raise SystemExit("'projects' must be a list")
    projects: list[dict[str, Any]] = []
    for item in raw:
        if isinstance(item, str):
            projects.append({"project": item, "branch": default_branch})
        elif isinstance(item, dict) and item.get("project"):
            projects.append({
                "project": str(item["project"]),
                "branch": item.get("branch") or default_branch,
            })
        else:
            raise SystemExit(f"Invalid projects entry: {item!r}")
    return projects


def resolve_output(
    cli_output: str | None, config_output: Any, config_dir: Path | None
) -> Path:
    if cli_output:
        return Path(cli_output).expanduser()
    if config_output:
        result = Path(str(config_output)).expanduser()
        if not result.is_absolute() and config_dir is not None:
            result = config_dir / result
        return result
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    return Path(__file__).resolve().parent / "output" / f"release_issues_{stamp}.md"


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="按 GitLab Milestone（或 Git tag）汇总 Issue，输出 Markdown 报告。",
    )
    parser.add_argument(
        "--config",
        help="配置文件路径；默认使用脚本同目录的 config.json（存在时）",
    )
    parser.add_argument(
        "--gitlab-url",
        help=f"GitLab 地址，例如 https://gitlab.example.com（默认 {DEFAULT_GITLAB_URL}）",
    )
    parser.add_argument(
        "--project",
        action="append",
        metavar="PROJECT",
        help="项目路径或 ID，可重复指定；指定后覆盖配置文件中的 projects",
    )
    parser.add_argument("--branch", help="目标分支；默认取各项目的默认分支（仅 tag 模式）")
    parser.add_argument(
        "--group-by",
        choices=("milestone", "tag"),
        default=None,
        help="汇总方式：milestone（默认，按里程碑）或 tag（按 Git 标签）",
    )
    parser.add_argument(
        "--milestone-state",
        choices=("all", "active", "closed"),
        default=None,
        help="milestone 模式下筛选里程碑状态，默认 all",
    )
    parser.add_argument(
        "--token",
        help="GitLab Personal Access Token；建议改用 GITLAB_TOKEN 环境变量",
    )
    parser.add_argument(
        "--output",
        help="输出 Markdown 路径；默认 output/release_issues_<时间>.md",
    )
    parser.add_argument(
        "--include-unreleased",
        dest="include_unreleased",
        action="store_true",
        default=None,
        help="tag 模式下额外汇总最新 tag 之后合并的 MR",
    )
    parser.add_argument(
        "--insecure",
        action="store_true",
        help="跳过 HTTPS 证书校验（自签名证书时使用）",
    )
    parser.add_argument("--timeout", type=int, help="HTTP 超时秒数，默认 30")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    config, config_dir = load_config(args.config)

    token = (
        args.token
        or os.environ.get("GITLAB_TOKEN")
        or os.environ.get("GITLAB_PRIVATE_TOKEN")
        or config.get("token")
    )
    token = str(token).strip() if token else ""
    if not token:
        print(
            "ERROR: missing GitLab token. Set GITLAB_TOKEN, pass --token, "
            "or set 'token' in config.json.",
            file=sys.stderr,
        )
        return 2

    raw_projects = args.project if args.project else config.get("projects") or []
    if not raw_projects:
        print(
            "ERROR: no projects. Pass --project or set 'projects' in config.json.",
            file=sys.stderr,
        )
        return 2

    projects = normalize_projects(raw_projects, config.get("branch"))
    if args.branch:
        for project_cfg in projects:
            project_cfg["branch"] = args.branch

    group_by = args.group_by or config.get("group_by") or "milestone"
    if group_by not in ("milestone", "tag"):
        print(f"ERROR: invalid group_by: {group_by}", file=sys.stderr)
        return 2
    milestone_state = args.milestone_state or config.get("milestone_state") or "all"
    if milestone_state not in ("all", "active", "closed"):
        print(f"ERROR: invalid milestone_state: {milestone_state}", file=sys.stderr)
        return 2

    include_unreleased = (
        args.include_unreleased
        if args.include_unreleased is not None
        else bool(config.get("include_unreleased", False))
    )
    if group_by == "milestone" and include_unreleased:
        print(
            "WARN: --include-unreleased only applies to tag mode, ignored.",
            file=sys.stderr,
        )
    verify = bool(config.get("verify_ssl", True)) and not args.insecure
    if not verify:
        import urllib3

        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

    timeout = args.timeout or int(config.get("timeout") or 30)
    gitlab_url = args.gitlab_url or config.get("gitlab_url") or DEFAULT_GITLAB_URL
    output = resolve_output(args.output, config.get("output"), config_dir)

    client = GitLabClient(gitlab_url, token, timeout=timeout, verify=verify)

    def log(message: str) -> None:
        print(message, file=sys.stderr)

    results: list[ProjectResult] = []
    for project_cfg in projects:
        if group_by == "milestone":
            results.append(
                collect_project_milestones(client, project_cfg, milestone_state, log)
            )
        else:
            results.append(
                collect_project_tags(client, project_cfg, include_unreleased, log)
            )

    report = render_report(results, datetime.now().astimezone(), group_by)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(report, encoding="utf-8")
    print(f"Report written: {output}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except GitLabError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)
    except KeyboardInterrupt:
        print("Interrupted.", file=sys.stderr)
        sys.exit(130)
