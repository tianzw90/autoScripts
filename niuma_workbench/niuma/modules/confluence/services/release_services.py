# -*- coding: utf-8 -*-
"""根据 GitLab 分支提交自动判定本次版本的发版服务。

规则：
- 分组 supply-chain-fulfillment 下：
  - platform-srv：后端服务（platform-xxx-srv → xxx）
  - platform-web：前端服务（统一记为「前端」）
  - platform-common：工作流回调（统一记为 activiti）
- 判定「这一版发生过变化」：feature 分支在
  (上一版本日期, 当前版本日期] 区间内有提交（按本机时区的提交日期比较）。
- platform-common 下的项目没有 feature 分支时，回退到项目默认分支。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any, Callable, Dict, List, Optional, Tuple

from niuma.services.gitlab_client import (
    GitLabClient,
    GitLabError,
    milestone_version_date,
    parse_dt,
)


RELEASE_GROUP = "supply-chain-fulfillment"
RELEASE_BRANCH = "feature"
FRONTEND_SERVICE_NAME = "前端"
ACTIVITI_SERVICE_NAME = "activiti"

_BACKEND_SUBGROUPS = {"platform-srv", "srv"}
_FRONTEND_SUBGROUPS = {"platform-web", "web"}
_COMMON_SUBGROUPS = {"platform-common", "common"}

_KIND_ORDER = {"backend": 0, "activiti": 1, "frontend": 2}


@dataclass(frozen=True)
class ReleaseService:
    """本次版本需要发布的一个服务。"""

    name: str
    branch: str
    kind: str
    project: str
    commit_count: int = 0
    latest_commit_date: str = ""
    latest_commit_title: str = ""
    remark: str = "无"

    def table_row(self) -> Tuple[str, str, str]:
        return self.name, self.branch, self.remark


@dataclass(frozen=True)
class _ProjectService:
    kind: str
    name: str


def _backend_service_name(repo: str) -> str:
    name = repo
    if name.startswith("platform-"):
        name = name[len("platform-"):]
    if name.endswith("-srv"):
        name = name[: -len("-srv")]
    return name or repo


def classify_project(
    path_with_namespace: str,
    group: str = RELEASE_GROUP,
) -> Optional[_ProjectService]:
    """把项目路径归类为后端 / 前端 / activiti 服务；无关项目返回 None。"""
    clean_group = str(group or "").strip("/")
    prefix = clean_group + "/"
    path = str(path_with_namespace or "").strip("/")
    if not path.startswith(prefix):
        return None
    parts = [part for part in path[len(prefix):].split("/") if part]
    if len(parts) < 2:
        return None
    subgroup = parts[0]
    repo = parts[-1]
    if subgroup in _BACKEND_SUBGROUPS:
        return _ProjectService("backend", _backend_service_name(repo))
    if subgroup in _FRONTEND_SUBGROUPS:
        return _ProjectService("frontend", FRONTEND_SERVICE_NAME)
    if subgroup in _COMMON_SUBGROUPS:
        return _ProjectService("activiti", ACTIVITI_SERVICE_NAME)
    return None


def resolve_version_window(
    milestones: List[Dict[str, Any]],
    selected_milestone: Optional[Dict[str, Any]],
    version_text: str = "",
) -> Tuple[Optional[date], Optional[date]]:
    """返回 (上一版本日期, 当前版本日期)。

    优先使用选中的 GitLab 里程碑；没有选中时尝试从版本名称解析日期。
    上一版本取所有里程碑中早于当前版本日期的最大日期。
    """
    current_dt = None
    if selected_milestone is not None:
        current_dt = milestone_version_date(selected_milestone)
    text = str(version_text or "").strip()
    if current_dt is None and text:
        now_iso = datetime.now().astimezone().isoformat()
        current_dt = milestone_version_date(
            {"title": text, "created_at": now_iso}
        )
    if current_dt is None:
        return None, None

    current_date = current_dt.date()
    prev_dates: List[date] = []
    for milestone in milestones or []:
        dt = milestone_version_date(milestone)
        if dt is not None and dt.date() < current_date:
            prev_dates.append(dt.date())
    prev_date = max(prev_dates) if prev_dates else None
    return prev_date, current_date


def _resolve_branch(
    client: GitLabClient,
    project: Dict[str, Any],
    path: str,
    kind: str,
    branch: str,
    log: Callable[[str], None],
) -> Optional[str]:
    """返回实际要检查的分支名；platform-common 无 feature 时回退默认分支。"""
    try:
        branch_info = client.get_branch(path, branch)
    except GitLabError as exc:
        log(f"  跳过 {path}：查询分支 {branch} 失败（{exc}）")
        return None
    if branch_info is not None:
        return branch
    if kind == "activiti":
        default_branch = str(project.get("default_branch") or "").strip()
        if default_branch and default_branch != branch:
            try:
                fallback = client.get_branch(path, default_branch)
            except GitLabError as exc:
                log(f"  跳过 {path}：查询分支 {default_branch} 失败（{exc}）")
                return None
            if fallback is not None:
                return default_branch
    log(f"  跳过 {path}：不存在分支 {branch}")
    return None


def collect_release_services(
    client: GitLabClient,
    *,
    group: str = RELEASE_GROUP,
    branch: str = RELEASE_BRANCH,
    since_date: Optional[date] = None,
    until_date: Optional[date] = None,
    log_fn: Optional[Callable[[str], None]] = None,
) -> List[ReleaseService]:
    """按版本日期区间收集有变更的服务，按 后端 → activiti → 前端 排序。"""

    def log(message: str) -> None:
        if log_fn is not None:
            log_fn(message)

    if since_date is None or until_date is None:
        log("缺少版本日期范围，跳过发版服务变更检测。")
        return []
    if since_date >= until_date:
        log(
            f"版本日期范围异常（上一版本 {since_date}，当前版本 {until_date}），"
            "跳过发版服务变更检测。"
        )
        return []

    tz = datetime.now().astimezone().tzinfo
    since_iso = datetime.combine(
        since_date + timedelta(days=1), time.min, tzinfo=tz
    ).isoformat()
    until_iso = (
        datetime.combine(until_date + timedelta(days=1), time.min, tzinfo=tz)
        - timedelta(seconds=1)
    ).isoformat()

    projects = client.get_group_projects(group)
    log(
        f"检测发版服务：分支 {branch}，版本窗口 {since_date} ~ {until_date}"
        f"（不含 {since_date}），项目 {len(projects)} 个。"
    )

    services: Dict[str, ReleaseService] = {}
    for project in projects:
        if project.get("archived"):
            continue
        path = str(project.get("path_with_namespace") or "")
        info = classify_project(path, group)
        if info is None:
            continue
        use_branch = _resolve_branch(
            client, project, path, info.kind, branch, log
        )
        if use_branch is None:
            continue
        commits = client.get_branch_commits(
            path, use_branch, since=since_iso, until=until_iso
        )
        in_window: List[Tuple[date, Dict[str, Any]]] = []
        for commit in commits:
            dt = parse_dt(commit.get("committed_date") or commit.get("created_at"))
            if dt is None:
                continue
            local_day = dt.astimezone(tz).date()
            if since_date < local_day <= until_date:
                in_window.append((local_day, commit))
        if not in_window:
            continue

        in_window.sort(key=lambda item: item[0])
        latest_day, latest = in_window[-1]
        latest_date = latest_day.isoformat()
        latest_title = str(latest.get("title") or "").strip()
        count = len(in_window)
        log(
            f"  {info.name}（{path}，{use_branch}）：{count} 个提交，"
            f"最近 {latest_date} {latest_title}"
        )

        existing = services.get(info.name)
        if existing is not None:
            newer = latest_date >= existing.latest_commit_date
            services[info.name] = ReleaseService(
                name=existing.name,
                branch=existing.branch,
                kind=existing.kind,
                project=f"{existing.project}, {path}",
                commit_count=existing.commit_count + count,
                latest_commit_date=max(existing.latest_commit_date, latest_date),
                latest_commit_title=(
                    latest_title if newer else existing.latest_commit_title
                ),
                remark=existing.remark,
            )
        else:
            services[info.name] = ReleaseService(
                name=info.name,
                branch=use_branch,
                kind=info.kind,
                project=path,
                commit_count=count,
                latest_commit_date=latest_date,
                latest_commit_title=latest_title,
            )

    ordered = sorted(
        services.values(),
        key=lambda service: (_KIND_ORDER.get(service.kind, 9), service.name),
    )
    if ordered:
        log(
            "发版服务："
            + "、".join(f"{service.name}({service.branch})" for service in ordered)
        )
    else:
        log("未检测到本次版本有变更的发版服务。")
    return ordered
