"""提示词工坊常量与默认值（对应原 ContextForge shared/defaults.ts）。"""

from __future__ import annotations

from typing import Dict, List, Tuple

SCENARIO_LABELS: Dict[str, str] = {
    "feature_mod": "功能改造 / 需求迭代",
    "ui_interaction": "界面交互 / 原型",
    "data_query": "数据取数 / 报表口径",
    "acceptance": "验收标准 / 测试用例",
}

SCENARIO_DESCRIPTIONS: Dict[str, str] = {
    "feature_mod": "在现有功能上新增或调整业务逻辑，例如“列表加个导出按钮，要按部门过滤”",
    "ui_interaction": "页面交互与原型细节，例如“点提交后弹窗提示，按钮置灰防重复点击”",
    "data_query": "取数规则与报表统计口径，例如“统计本月各区域已完成的工单数量”",
    "acceptance": "把需求转成可逐条核验的验收标准与测试用例",
}

SCENARIO_ORDER: Tuple[str, ...] = (
    "feature_mod",
    "ui_interaction",
    "data_query",
    "acceptance",
)

STATUS_LABELS: Dict[str, str] = {
    "draft": "待澄清",
    "clarified": "已编译",
    "confirmed": "已定稿",
    "archived": "已归档",
}

RULE_SEVERITY_LABELS: Dict[str, str] = {
    "must": "必须",
    "should": "建议",
    "info": "提示",
}

RULE_CATEGORIES: List[Tuple[str, str]] = [
    ("general", "通用"),
    ("db", "数据库"),
    ("api", "接口"),
    ("frontend", "前端"),
    ("security", "安全"),
    ("workflow", "工作流"),
]

RULE_CATEGORY_LABELS: Dict[str, str] = dict(RULE_CATEGORIES)

ENFORCEMENT_LABELS: Dict[str, str] = {
    "prompt": "提示约束",
    "hook": "Hook 拦截",
    "hybrid": "混合",
}

COMPILE_TARGET_LABELS: Dict[str, str] = {
    "agents_md": "根目录 AGENTS.md",
    "claude_md": "CLAUDE.md",
    "cursor_mdc": ".cursor/rules/*.mdc",
    "hooks": "Hooks 红线护栏",
}

ALL_TARGETS: Tuple[str, ...] = (
    "agents_md",
    "claude_md",
    "cursor_mdc",
    "hooks",
)

DEFAULT_MCP_PORT = 17890
DEFAULT_SHORTCUT = "Alt+Shift+P"

DEFAULT_SETTINGS: Dict[str, Dict[str, object]] = {
    "llm": {"profiles": [], "fastProfileId": "", "strongProfileId": ""},
    "mcp": {"port": DEFAULT_MCP_PORT},
    "shortcut": {"enabled": True, "accelerator": DEFAULT_SHORTCUT},
    "ui": {"theme": "light", "mode": "biz"},
}
