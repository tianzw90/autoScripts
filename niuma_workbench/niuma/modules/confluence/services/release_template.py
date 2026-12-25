# -*- coding: utf-8 -*-
"""知识库发布页默认模板（Confluence Storage Format）与模板渲染。

模板是用户可编辑的 Storage Format 文本，支持以下占位符：

- ``{{issue_table}}``：根据 GitLab 版本 Issue 自动生成的表格
- ``{{issue_count}}``：Issue 数量
- ``{{version}}``：GitLab 版本 / 里程碑名称
- ``{{title}}``：页面标题
- ``{{generated_at}}``：生成时间
- ``{{sql_flow_url}}``：变更 SQL 流程链接
- ``{{release_services}}``：根据 feature 分支变更自动生成的发版服务表格

用户在「知识库发布」模块中选择模板；生成页面时替换占位符。
"""

from __future__ import annotations

import re
from datetime import datetime
from html import escape

GITLAB_ISSUE_BASE = "http://192.168.5.153/supply-chain-fulfillment/i/issues"
SQL_FLOW_PROJECT = "supply-chain-fulfillment/platform-dev-ops/sql_script_flow"
SQL_FLOW_DEFAULT_BRANCH = "2026.12.03"
SQL_FLOW_URL = (
    "http://192.168.5.153/"
    f"{SQL_FLOW_PROJECT}/tree/{SQL_FLOW_DEFAULT_BRANCH}"
)

DEFAULT_TEMPLATE_NAME = "默认发布模板"

TEMPLATE_PLACEHOLDERS = {
    "{{issue_table}}": "根据版本 Issue 自动生成的表格",
    "{{issue_count}}": "Issue 数量",
    "{{version}}": "GitLab 版本 / 里程碑名称",
    "{{title}}": "页面标题",
    "{{generated_at}}": "生成时间",
    "{{sql_flow_url}}": "变更 SQL 流程链接（按所选 SQL 分支生成）",
    "{{release_services}}": "发版服务表（按版本区间内 feature 分支有变更的服务生成）",
}

DEFAULT_RELEASE_SERVICES_EMPTY = "本次版本未检测到有变更的发版服务。"


def _cell(value) -> str:
    if isinstance(value, tuple) and value and value[0] == "raw":
        return f"<td>{value[1]}</td>"
    text = "" if value is None else str(value)
    if not text:
        return "<td>&nbsp;</td>"
    return f"<td>{escape(text)}</td>"


def _table(headers: list[str], rows: list[tuple],
           empty_message: str = "") -> str:
    parts = ["<table><tbody>"]
    parts.append(
        "<tr>" + "".join(f"<th>{escape(str(h))}</th>" for h in headers) + "</tr>"
    )
    if not rows and empty_message:
        parts.append(
            f'<tr><td colspan="{len(headers)}">'
            f"{escape(empty_message)}</td></tr>"
        )
    else:
        for row in rows:
            parts.append("<tr>" + "".join(_cell(value) for value in row) + "</tr>")
    parts.append("</tbody></table>")
    return "".join(parts)


def _normalize_issue_row(row: tuple) -> tuple:
    """兼容新旧两种 Issue 行格式。

    新格式：(iid, 标题, 状态, 里程碑, 负责人, URL)
    旧格式：(iid, 标题, 状态, 类型, 标签, 里程碑, 负责人, 来源, URL)
    """
    if len(row) >= 8:
        iid, title, state = row[0], row[1], row[2]
        milestone, assignee = row[5], row[6]
        url = (row[8] if len(row) > 8 else "") or f"{GITLAB_ISSUE_BASE}/{iid}"
        return iid, title, state, milestone, assignee, url
    if len(row) >= 6:
        iid, title, state, milestone, assignee, url = row[:6]
        return (
            iid,
            title,
            state,
            milestone,
            assignee,
            url or f"{GITLAB_ISSUE_BASE}/{iid}",
        )
    raise ValueError("Issue 行至少需要 6 列")


def build_issue_table(
    issue_rows=None,
    issue_empty_message: str = "该版本没有关联 Issue。",
) -> str:
    """生成知识库 Issue 表格：Issue / 标题 / 状态 / 里程碑 / 负责人。"""
    rows = [] if issue_rows is None else list(issue_rows)
    table_rows = []
    for row in rows:
        iid, title, state, milestone, assignee, url = _normalize_issue_row(row)
        link = f'<a href="{escape(str(url), quote=True)}">#{escape(str(iid))}</a>'
        table_rows.append(
            (("raw", link), title, state, milestone, assignee)
        )
    return _table(
        ["Issue", "标题", "状态", "里程碑", "负责人"],
        table_rows,
        empty_message=issue_empty_message,
    )


def build_release_services_table(
    services=None,
    empty_message: str = DEFAULT_RELEASE_SERVICES_EMPTY,
) -> str:
    """生成发版服务表格：序号 / 服务名称 / 分支 / 备注。

    ``services`` 每项为 ``(服务名称, 分支 / Tag, 备注)`` 或仅前两项。
    """
    rows = [] if services is None else list(services)
    table_rows = []
    for index, row in enumerate(rows, start=1):
        if isinstance(row, str):
            name, branch, remark = row, "feature", "无"
        elif len(row) >= 3:
            name, branch, remark = row[0], row[1], row[2]
        elif len(row) == 2:
            name, branch, remark = row[0], row[1], "无"
        else:
            raise ValueError("发版服务行至少需要 2 列")
        table_rows.append((str(index), name, branch, remark))
    return _table(
        ["序号", "服务名称", "分支 / Tag", "备注（如 Nacos 配置变更）"],
        table_rows,
        empty_message,
    )


def upgrade_legacy_default_template(template: str) -> str:
    """把旧版默认模板「二、发版服务」里的静态表格升级为占位符。

    仅当该章节的表格包含「服务名称」与「分支」表头时才替换，避免误改
    用户自定义表格；已经包含 ``{{release_services}}`` 的模板原样返回。
    """
    if not template or "{{release_services}}" in template:
        return template
    anchor = template.find("二、发版服务")
    if anchor < 0:
        return template
    next_h2 = template.find("<h2", anchor)
    region_end = next_h2 if next_h2 != -1 else len(template)
    region = template[anchor:region_end]
    table_start = region.find("<table")
    if table_start < 0:
        return template
    table_end = region.find("</table>", table_start)
    if table_end < 0:
        return template
    table_end += len("</table>")
    table_html = region[table_start:table_end]
    if "服务名称" not in table_html or "分支" not in table_html:
        return template
    abs_start = anchor + table_start
    abs_end = anchor + table_end
    return (
        template[:abs_start]
        + "{{release_services}}"
        + template[abs_end:]
    )


# 默认八段式模板：内容可以直接在「编辑模板」中修改。
DEFAULT_PAGE_TEMPLATE = "".join(
    [
        "<h2>一、上线内容</h2>",
        "<p>版本：{{version}} · Issue：{{issue_count}} 条 · "
        "生成时间：{{generated_at}}</p>",
        "<p>简述本次发版的核心功能、Bug 修复或优化点</p>",
        "{{issue_table}}",
        "<h2>二、发版服务</h2>",
        "<p>请按部署顺序依次执行，标注特殊启动参数或配置变更。</p>",
        "{{release_services}}",
        "<h2>三、表结构变动</h2>",
        "<p>若无变动请填“无”。涉及大表（百万级以上）加字段/索引请务必标注。</p>",
        _table(
            ["数据库类型", "表名", "变动类型", "变动说明"],
            [
                ("履约库-内网", "SCF_FRAME_ALLOC", "新增表", ""),
                ("", "SCF_FRAME_ALLOC_RECORD", "新增表", ""),
                ("", "CONTRACT_INFO", "修改表", "新增字段IS_EXECUTE"),
                ("", "TEMP_CONTRACT_INFO", "修改表", "新增字段IS_EXECUTE"),
                ("履约库-移动业务区", "CONTRACT_INFO", "修改表", "新增字段IS_EXECUTE"),
                ("履约库-前置区", "CONTRACT_INFO", "修改表", "新增字段IS_EXECUTE"),
            ],
        ),
        "<h2>四、工作流配置</h2>",
        "<p>若无变动请填“无”。（如 Activiti / Flowable 等流程引擎配置）</p>",
        _table(
            ["流程名称", "流程编码", "变更sql"],
            [("合同履约启动工作台", "SCF_FRAME_ALLOC", "")],
        ),
        "<h2>五、光闸配置</h2>",
        "<p>若无变动请填“无”。（涉及内外网隔离、网闸/光闸端口及白名单策略）</p>",
        _table(["方向", "表名"], [("内网 -> 外网", "")]),
        "<h2>六、定时器配置</h2>",
        "<p>若无变动请填“无”。（如 XXL-Job / Quartz / 系统定时任务）</p>",
        _table(
            ["任务描述", "负责人", "任务方法名", "执行器 / 服务",
             "Cron 表达式", "操作类型", "初始状态", "说明"],
            [
                (
                    "扫描合同并启动工作台分配流程",
                    "xxl",
                    "scanFrameAllocGenerateRecord",
                    "履约过程",
                    "0 0 0 * * ?",
                    "新增",
                    "启动",
                    "每天凌晨0点扫描合同并启动工作台分配流程",
                ),
                (
                    "新合同即时评价下发",
                    "xxl",
                    "autoModelEvaluationIssueJsNewContract",
                    "履约过程",
                    "0 0 0 1 * ?",
                    "新增",
                    "停用",
                    "每月1号凌晨0点扫描符合条件的新合同下发即时评价",
                ),
            ],
        ),
        "<h2>七、系统参数变更</h2>",
        "<p>系统参数变动，需要生产改动的记录，能执行sql的不需要记录</p>",
        _table(
            ["参数编码", "参数名", "变动类型", "变动内容"],
            [
                (
                    "ACTIVITI_TODO_CUSTOM_TAB",
                    "待办自定义tab页面",
                    "修改参数",
                    (
                        "raw",
                        "<p>去掉参数</p><pre>"
                        + escape(
                            '{\n'
                            '    "tabName": "进度上报",\n'
                            '    "tabVue": "OrderInfoTodoListPage",\n'
                            '    "showFlag": ""\n'
                            "}"
                        )
                        + "</pre>",
                    ),
                ),
                (
                    "LEDGER_BUSI_ROLE_PARAM",
                    "台账业务角色参数",
                    "修改参数",
                    (
                        "raw",
                        "<p>添加参数</p><pre>"
                        + escape(
                            '"frameAllocRecord": {\n'
                            '    "all": "SCF-YLLYJL,YW_ADMIN",\n'
                            '    "executeOwner": "SCF-GZT-QD",\n'
                            '    "executeOrg": "",\n'
                            '    "executeDept": ""\n'
                            "}"
                        )
                        + "</pre>",
                    ),
                ),
            ],
        ),
        "<h2>八、变更 SQL</h2>",
        "<p>请严格按照顺序在对应数据库执行，建议提前做好数据备份。</p>",
        '<p><a href="{{sql_flow_url}}">{{sql_flow_url}}</a></p>',
    ]
)


def render_release_template(
    template: str,
    issue_rows=None,
    issue_empty_message: str = "该版本没有关联 Issue。",
    version: str = "",
    title: str = "",
    generated_at: str = "",
    sql_flow_url: str = "",
    release_services=None,
    release_empty_message: str = DEFAULT_RELEASE_SERVICES_EMPTY,
) -> str:
    """把 Issue 表、发版服务表与模板变量填入用户选择的模板。"""
    rows = [] if issue_rows is None else list(issue_rows)
    timestamp = generated_at or datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    values = {
        "{{issue_table}}": build_issue_table(rows, issue_empty_message),
        "{{release_services}}": build_release_services_table(
            release_services, release_empty_message
        ),
        "{{issue_count}}": str(len(rows)),
        "{{version}}": escape(str(version or "")),
        "{{title}}": escape(str(title or "")),
        "{{generated_at}}": escape(timestamp),
        "{{sql_flow_url}}": escape(
            sql_flow_url or SQL_FLOW_URL, quote=True
        ),
    }
    rendered = template or ""
    # 有些模板会把占位符包在段落里；表格是块级元素，先去掉外层 <p>。
    for block_key in ("{{issue_table}}", "{{release_services}}"):
        rendered = re.sub(
            rf"<p\b[^>]*>(?:\s|&nbsp;)*{re.escape(block_key)}"
            r"(?:\s|&nbsp;)*</p>",
            block_key,
            rendered,
        )
    for key, value in values.items():
        if key in ("{{issue_table}}", "{{release_services}}"):
            continue
        rendered = rendered.replace(key, value)
    # 表格最后插入，避免其他文本里恰好出现占位符时被二次替换；
    # 发版服务先插入，Issue 表格最后插入。
    rendered = rendered.replace(
        "{{release_services}}", values["{{release_services}}"]
    )
    rendered = rendered.replace("{{issue_table}}", values["{{issue_table}}"])
    return rendered


def build_release_storage(
    issue_rows=None,
    issue_empty_message: str = "该版本没有关联 Issue。",
    version: str = "",
    title: str = "",
    sql_flow_url: str = "",
    release_services=None,
    release_empty_message: str = DEFAULT_RELEASE_SERVICES_EMPTY,
) -> str:
    """使用默认模板生成知识库发布页 Storage Format。"""
    return render_release_template(
        DEFAULT_PAGE_TEMPLATE,
        issue_rows=issue_rows,
        issue_empty_message=issue_empty_message,
        version=version,
        title=title,
        sql_flow_url=sql_flow_url,
        release_services=release_services,
        release_empty_message=release_empty_message,
    )
