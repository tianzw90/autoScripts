"""规则编译器：原子规则 -> AGENTS.md / CLAUDE.md / .cursor/rules/*.mdc / Hooks / .git/info/exclude。"""

from __future__ import annotations

import json
import math
import os
import re
from typing import Any, Dict, Iterable, List, Optional

from niuma.modules.forge.constants import RULE_CATEGORY_LABELS
from niuma.modules.forge.globmatch import normalize_path

EXCLUDE_BEGIN = "# >>> ContextForge Managed Begin"
EXCLUDE_END = "# <<< ContextForge Managed End"

SEVERITY_RANK = {"must": 0, "should": 1, "info": 2}


def count_lines(text: str) -> int:
    if not text:
        return 0
    normalized = text[:-1] if text.endswith("\n") else text
    return len(normalized.split("\n"))


def estimate_tokens(text: str) -> int:
    cjk = 0
    other = 0
    for ch in text:
        code = ord(ch)
        if 0x2E80 <= code <= 0x9FFF or 0xFF00 <= code <= 0xFFEF:
            cjk += 1
        else:
            other += 1
    return math.ceil(cjk + other / 4)


def _sort_rules(rules: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return sorted(
        rules,
        key=lambda r: (
            SEVERITY_RANK.get(r.get("severity", "info"), 3),
            int(r.get("sortOrder", 100)),
            int(r.get("id", 0)),
        ),
    )


def _is_global_glob(glob: str) -> bool:
    g = normalize_path(glob)
    return g in ("**/*", "*", "**") or g.startswith("**/")


def is_global_rule(rule: Dict[str, Any]) -> bool:
    globs = rule.get("scopeGlobs") or []
    if len(globs) == 0:
        return True
    return any(_is_global_glob(g) for g in globs)


def module_dir_of(rule: Dict[str, Any]) -> str:
    """取规则所属的模块目录前缀（例如 backend/** -> backend，apps/web/** -> apps/web）。"""
    for raw in rule.get("scopeGlobs") or []:
        glob = normalize_path(raw)
        if _is_global_glob(glob):
            continue
        prefix: List[str] = []
        for seg in glob.split("/"):
            if re.search(r"[*?\[\]{}]", seg):
                break
            prefix.append(seg)
        if prefix:
            return "/".join(prefix)
    return "docs"


def _render_rule_block(rule: Dict[str, Any], heading: str) -> List[str]:
    lines: List[str] = []
    lines.append(f"{heading} [{rule.get('severity', '')}] {rule.get('title', '')}（`{rule.get('ruleKey', '')}`）")
    globs = "、".join(f"`{g}`" for g in (rule.get("scopeGlobs") or []))
    lines.append(f"- 生效路径：{globs}")
    if rule.get("antiPattern"):
        lines.append(f"- 禁止：{rule['antiPattern']}")
    lines.append(f"- 推荐：{rule.get('preferredPattern', '')}")
    if rule.get("verifyCmd"):
        lines.append(f"- 专项验收：`{rule['verifyCmd']}`")
    if rule.get("enforcement") in ("hook", "hybrid") and rule.get("hookPattern"):
        lines.append(f"- Hook 拦截：`{rule['hookPattern']}`")
    lines.append("")
    return lines


def _tech_stack_lines(project: Dict[str, Any]) -> List[str]:
    s = project.get("techStack") or {}
    items = [
        f"- 语言：{'、'.join(s['languages'])}" if s.get("languages") else "",
        f"- 框架：{'、'.join(s['frameworks'])}" if s.get("frameworks") else "",
        f"- 数据库：{'、'.join(s['databases'])}" if s.get("databases") else "",
        f"- 构建工具：{'、'.join(s['buildTools'])}" if s.get("buildTools") else "",
    ]
    items = [i for i in items if i]
    return items if items else ["- 暂无识别结果（可在「本地仓库总览」中重新扫描）"]


def _build_root_agents_md(
    project: Dict[str, Any],
    global_rules: List[Dict[str, Any]],
    module_groups: Dict[str, List[Dict[str, Any]]],
    overflow_rules: List[Dict[str, Any]],
    golden_files: List[Dict[str, Any]],
) -> str:
    lines: List[str] = []
    lines.append(f"# AGENTS.md — {project.get('name', '')}")
    lines.append("")
    lines.append(
        "> 本文件由 ContextForge Desktop 自动编译生成，请勿手动编辑；修改规则请在客户端「规则工坊」中调整后重新编译。"
    )
    lines.append("")

    lines.append("## 验证命令")
    verify_cmds = project.get("verifyCmds") or []
    if not verify_cmds:
        lines.append("- （未登记验证命令）")
    else:
        for cmd in verify_cmds:
            lines.append(f"- {cmd.get('label', '')}（{cmd.get('scope', '')}）：`{cmd.get('command', '')}`")
    lines.append("")

    lines.append("## 技术栈强约束")
    lines.extend(_tech_stack_lines(project))
    lines.append("")

    lines.append("## 全局规则")
    if not global_rules:
        lines.append("（暂无全局规则）")
        lines.append("")
    else:
        for rule in global_rules:
            lines.extend(_render_rule_block(rule, "###"))

    lines.append("## 标杆示范文件")
    if not golden_files:
        lines.append("- （尚未确认标杆文件）")
    else:
        for g in golden_files:
            lines.append(f"- `{g.get('path', '')}` — {g.get('purpose', '')}")
    lines.append("")

    lines.append("## 子模块规则索引")
    module_keys = sorted(module_groups.keys())
    if not module_keys and not overflow_rules:
        lines.append("- （无子模块规则）")
    else:
        for mod in module_keys:
            rules = module_groups.get(mod) or []
            keys = "、".join(r.get("ruleKey", "") for r in rules)
            lines.append(f"- `{mod}/AGENTS.md` — {mod} 模块规则（{len(rules)} 条）：{keys}")
        if overflow_rules:
            keys = "、".join(r.get("ruleKey", "") for r in overflow_rules)
            lines.append(
                f"- `docs/AGENTS.md` — 全局补充规则（{len(overflow_rules)} 条，超出根目录行数预算后自动降级）：{keys}"
            )
    lines.append("")
    return "\n".join(lines).rstrip("\n") + "\n"


def _build_module_agents_md(project: Dict[str, Any], module_dir: str, rules: List[Dict[str, Any]]) -> str:
    lines: List[str] = []
    lines.append(f"# AGENTS.md — {module_dir} 模块")
    lines.append("")
    lines.append(
        f"> 由 ContextForge Desktop 自动生成（{project.get('name', '')}）。全局规则、验证命令与标杆文件见仓库根目录 `AGENTS.md`。"
    )
    lines.append("")
    lines.append("## 模块规则")
    for rule in rules:
        lines.extend(_render_rule_block(rule, "###"))
    return "\n".join(lines).rstrip("\n") + "\n"


def _build_overflow_agents_md(project: Dict[str, Any], rules: List[Dict[str, Any]], budget: int) -> str:
    lines: List[str] = []
    lines.append("# AGENTS.md — 全局补充规则")
    lines.append("")
    lines.append(
        f"> {project.get('name', '')}：根目录 AGENTS.md 超出 {budget} 行行数预算，以下低优先级 / 提示级全局规则已自动降级至本文件，仍然生效。"
    )
    lines.append("")
    lines.append("## 补充规则")
    for rule in rules:
        lines.extend(_render_rule_block(rule, "###"))
    return "\n".join(lines).rstrip("\n") + "\n"


def _build_claude_md() -> str:
    return "\n".join(
        [
            "# CLAUDE.md",
            "",
            "> 本文件由 ContextForge Desktop 自动生成。详细的项目规则、验证命令与标杆文件统一维护在根目录 `AGENTS.md`，避免重复维护。",
            "",
            "@AGENTS.md",
            "",
            "## 工作流纪律",
            "",
            "1. 先只读排查：修改任何代码之前，先阅读相关文件并定位影响面，输出修改清单等待研发确认。",
            "2. 确认后再修改代码，只做任务范围内的最小改动，严禁顺手重构无关代码。",
            "3. 修改完成后必须运行 `AGENTS.md` 中列出的验证命令，并在交付摘要中如实说明执行结果。",
            "4. 严格遵守 `AGENTS.md` 中的禁止 / 推荐条款与 Non-Goals，不臆造仓库中不存在的文件或接口。",
            "",
        ]
    )


def _sanitize_file_name(name: str) -> str:
    s = re.sub(r"[^a-z0-9_-]+", "-", name.strip().lower()).strip("-")
    return s or "rules"


def _build_mdc_file(category: str, rules: List[Dict[str, Any]]) -> str:
    all_global = all(is_global_rule(r) for r in rules)
    globs = sorted({normalize_path(g) for r in rules for g in (r.get("scopeGlobs") or [])})
    label = RULE_CATEGORY_LABELS.get(category, category)
    lines: List[str] = []
    lines.append("---")
    lines.append(f'description: "{label} 类规则（{len(rules)} 条，由 ContextForge 自动生成）"')
    lines.append(f"globs: {', '.join(globs)}")
    lines.append(f"alwaysApply: {'true' if all_global else 'false'}")
    lines.append("---")
    lines.append("")
    lines.append(f"# {label} 规则")
    lines.append("")
    for rule in rules:
        lines.append(f"## {rule.get('title', '')}")
        lines.append(f"- 规则键：`{rule.get('ruleKey', '')}`")
        lines.append(f"- 级别：{rule.get('severity', '')}")
        scope = "、".join(f"`{g}`" for g in (rule.get("scopeGlobs") or []))
        lines.append(f"- 生效路径：{scope}")
        if rule.get("antiPattern"):
            lines.append(f"- 禁止：{rule['antiPattern']}")
        lines.append(f"- 推荐：{rule.get('preferredPattern', '')}")
        if rule.get("verifyCmd"):
            lines.append(f"- 专项验收：`{rule['verifyCmd']}`")
        lines.append("")
    return "\n".join(lines).rstrip("\n") + "\n"


def _build_guard_script() -> str:
    lines = [
        "#!/usr/bin/env node",
        "// ContextForge 自动生成的 PreToolUse 红线拦截脚本（请勿手动编辑）",
        "import { readFileSync } from 'node:fs'",
        "import { dirname, join } from 'node:path'",
        "import { fileURLToPath } from 'node:url'",
        "",
        "const here = dirname(fileURLToPath(import.meta.url))",
        "const rules = JSON.parse(readFileSync(join(here, 'rules.json'), 'utf8'))",
        "",
        "let raw = ''",
        "for await (const chunk of process.stdin) raw += chunk",
        "let payload = {}",
        "try { payload = JSON.parse(raw || '{}') } catch { payload = {} }",
        "const input = payload.tool_input ?? {}",
        "const targets = [input.file_path, input.command].filter((v) => typeof v === 'string')",
        "",
        "for (const rule of rules) {",
        "  let re",
        "  try { re = new RegExp(rule.hookPattern, 'i') } catch { continue }",
        "  if (targets.some((t) => re.test(t))) {",
        "    console.error(`[ContextForge 红线拦截] ${rule.title}（${rule.ruleKey}）`)",
        "    console.error(`禁止：${rule.antiPattern}`)",
        "    console.error(`推荐：${rule.preferredPattern}`)",
        "    process.exit(2)",
        "  }",
        "}",
        "process.exit(0)",
    ]
    return "\n".join(lines) + "\n"


def _build_pre_commit_script() -> str:
    lines = [
        "#!/bin/sh",
        "# ContextForge pre-commit 红线护栏模板",
        "# 启用方式：cp .contextforge/hooks/pre-commit .git/hooks/pre-commit && chmod +x .git/hooks/pre-commit",
        "STAGED=$(git diff --cached --name-only --diff-filter=ACMR)",
        "for f in $STAGED; do",
        "  printf '{\"tool_input\":{\"file_path\":\"%s\"}}' \"$f\" | node .contextforge/hooks/pretooluse-guard.mjs || exit 1",
        "done",
        "exit 0",
    ]
    return "\n".join(lines) + "\n"


def _build_hook_files(rules: List[Dict[str, Any]]) -> List[Dict[str, str]]:
    hook_rules = [
        r
        for r in rules
        if r.get("enforcement") in ("hook", "hybrid") and (r.get("hookPattern") or "").strip()
    ]
    if not hook_rules:
        return []
    rules_json = json.dumps(
        [
            {
                "ruleKey": r.get("ruleKey"),
                "title": r.get("title"),
                "hookPattern": r.get("hookPattern"),
                "antiPattern": r.get("antiPattern"),
                "preferredPattern": r.get("preferredPattern"),
                "severity": r.get("severity"),
            }
            for r in hook_rules
        ],
        ensure_ascii=False,
        indent=2,
    )
    settings = {
        "hooks": {
            "PreToolUse": [
                {
                    "matcher": "Edit|Write|MultiEdit",
                    "hooks": [{"type": "command", "command": "node .contextforge/hooks/pretooluse-guard.mjs"}],
                }
            ]
        }
    }
    return [
        {"relativePath": ".contextforge/hooks/rules.json", "content": f"{rules_json}\n"},
        {"relativePath": ".contextforge/hooks/pretooluse-guard.mjs", "content": _build_guard_script()},
        {"relativePath": ".contextforge/hooks/pre-commit", "content": _build_pre_commit_script()},
        {
            "relativePath": ".claude/settings.local.json",
            "content": json.dumps(settings, ensure_ascii=False, indent=2) + "\n",
        },
    ]


def _make_file(relative_path: str, target: str, content: str) -> Dict[str, Any]:
    return {
        "relativePath": relative_path,
        "target": target,
        "content": content,
        "lineCount": count_lines(content),
        "existsOnDisk": False,
    }


def _find_last_index(items: List[Any], predicate) -> int:
    for i in range(len(items) - 1, -1, -1):
        if predicate(items[i]):
            return i
    return -1


def compile_rules(
    project: Dict[str, Any], rules: List[Dict[str, Any]], targets: List[str]
) -> Dict[str, Any]:
    budget = project.get("rootLineBudget") or 0
    if budget <= 0:
        budget = 120
    enabled = _sort_rules([r for r in rules if r.get("enabled")])

    all_global_rules = [r for r in enabled if is_global_rule(r)]
    module_groups: Dict[str, List[Dict[str, Any]]] = {}
    for rule in enabled:
        if is_global_rule(rule):
            continue
        directory = module_dir_of(rule)
        module_groups.setdefault(directory, []).append(rule)
    for directory, items in module_groups.items():
        module_groups[directory] = _sort_rules(items)

    warnings: List[str] = []
    candidate_global = list(_sort_rules(all_global_rules))
    overflow_global: List[Dict[str, Any]] = []
    golden_shown = list(project.get("goldenFiles") or [])

    def build() -> str:
        return _build_root_agents_md(
            project, candidate_global, module_groups, overflow_global, golden_shown
        )

    root_content = build()
    # 1) 先溢出 info 级全局规则（从优先级最低的末尾开始）
    while count_lines(root_content) > budget:
        idx = _find_last_index(candidate_global, lambda r: r.get("severity") == "info")
        if idx < 0:
            break
        moved = candidate_global.pop(idx)
        overflow_global.insert(0, moved)
        root_content = build()
    # 2) 仍超预算：继续溢出 should 级全局规则
    while count_lines(root_content) > budget:
        idx = _find_last_index(candidate_global, lambda r: r.get("severity") == "should")
        if idx < 0:
            break
        moved = candidate_global.pop(idx)
        overflow_global.insert(0, moved)
        root_content = build()
    # 3) 仍超预算：缩减标杆文件列表
    while count_lines(root_content) > budget and golden_shown:
        golden_shown = golden_shown[:-1]
        root_content = build()
    # 4) 仍超预算：从末尾溢出剩余全局规则（must 优先保留靠前的）
    while count_lines(root_content) > budget and len(candidate_global) > 1:
        moved = candidate_global.pop()
        overflow_global.insert(0, moved)
        root_content = build()

    root_line_count = count_lines(root_content)
    over_budget = root_line_count > budget
    moved_rule_keys = [r.get("ruleKey", "") for r in overflow_global]
    if overflow_global:
        warnings.append(
            f"根目录 AGENTS.md 行数预算为 {budget} 行，已将 {len(overflow_global)} 条规则自动降级溢出到 docs/AGENTS.md"
        )
    if over_budget:
        warnings.append(
            f"根目录 AGENTS.md 仍超出预算（{root_line_count} / {budget} 行），请精简规则或提高根目录行数预算"
        )

    files: List[Dict[str, Any]] = []
    if "agents_md" in targets:
        files.append(_make_file("AGENTS.md", "agents_md", root_content))
        for mod in sorted(module_groups.keys()):
            files.append(
                _make_file(
                    f"{mod}/AGENTS.md",
                    "agents_md",
                    _build_module_agents_md(project, mod, module_groups.get(mod) or []),
                )
            )
        if overflow_global:
            files.append(
                _make_file(
                    "docs/AGENTS.md",
                    "agents_md",
                    _build_overflow_agents_md(project, _sort_rules(overflow_global), budget),
                )
            )
    if "claude_md" in targets:
        files.append(_make_file("CLAUDE.md", "claude_md", _build_claude_md()))
    if "cursor_mdc" in targets:
        by_category: Dict[str, List[Dict[str, Any]]] = {}
        for rule in enabled:
            by_category.setdefault(rule.get("category", "general"), []).append(rule)
        for category in sorted(by_category.keys()):
            list_rules = by_category.get(category) or []
            files.append(
                _make_file(
                    f".cursor/rules/{_sanitize_file_name(category)}.mdc",
                    "cursor_mdc",
                    _build_mdc_file(category, list_rules),
                )
            )
    if "hooks" in targets:
        hook_files = _build_hook_files(enabled)
        if not hook_files:
            warnings.append("未找到 enforcement 为 hook/hybrid 且配置了 hookPattern 的规则，已跳过 Hooks 产物")
        else:
            for hf in hook_files:
                files.append(_make_file(hf["relativePath"], "hooks", hf["content"]))

    return {
        "files": files,
        "rootLineCount": root_line_count,
        "overBudget": over_budget,
        "budget": budget,
        "warnings": warnings,
        "movedRuleKeys": moved_rule_keys,
        "rootContent": root_content,
    }


def _is_within(root: str, abs_path: str) -> bool:
    root_norm = os.path.normcase(os.path.abspath(root))
    abs_norm = os.path.normcase(os.path.abspath(abs_path))
    return abs_norm != root_norm and abs_norm.startswith(root_norm + os.sep)


def attach_existing_content(root_path: str, files: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """读取磁盘上已存在的同名文件内容，填充 existsOnDisk / previousContent 供 Diff 预览。"""
    root = os.path.abspath(root_path)
    result: List[Dict[str, Any]] = []
    for file in files:
        abs_path = os.path.abspath(os.path.join(root, file["relativePath"]))
        new_file = dict(file)
        new_file["existsOnDisk"] = False
        new_file.pop("previousContent", None)
        if _is_within(root, abs_path) and os.path.exists(abs_path):
            try:
                with open(abs_path, "r", encoding="utf-8", newline="") as f:
                    prev = f.read()
                new_file["existsOnDisk"] = True
                new_file["previousContent"] = prev
            except OSError:
                pass
        result.append(new_file)
    return result


def apply_managed_exclude(existing: str, entries: Optional[List[str]]) -> str:
    """幂等更新受管标记区块；entries 为 None 或空数组时移除受管区块。"""
    lines = existing.replace("\r\n", "\n").split("\n")
    begin_idx = next((i for i, l in enumerate(lines) if l.strip() == EXCLUDE_BEGIN), -1)
    end_idx = -1
    if begin_idx >= 0:
        end_idx = next(
            (i for i in range(begin_idx + 1, len(lines)) if lines[i].strip() == EXCLUDE_END),
            -1,
        )
    has_block = begin_idx >= 0 and end_idx > begin_idx
    before = lines[:begin_idx] if has_block else list(lines)
    after = lines[end_idx + 1 :] if has_block else []

    while before and before[-1].strip() == "":
        before.pop()
    while after and after[0].strip() == "":
        after.pop(0)

    merged: List[str] = list(before)
    if entries:
        if merged:
            merged.append("")
        seen: List[str] = []
        for entry in entries:
            if entry not in seen:
                seen.append(entry)
        merged.extend([EXCLUDE_BEGIN, *seen, EXCLUDE_END])
    if after:
        if merged:
            merged.append("")
        merged.extend(after)
    if not merged:
        return ""
    return "\n".join(merged).rstrip("\n") + "\n"


def _resolve_git_dir(root: str) -> Optional[str]:
    git_path = os.path.join(root, ".git")
    if not os.path.exists(git_path):
        return None
    try:
        if os.path.isdir(git_path):
            return git_path
        with open(git_path, "r", encoding="utf-8", newline="") as f:
            content = f.read()
        m = re.search(r"gitdir:\s*(.+)", content)
        if m and m.group(1):
            git_dir = os.path.normpath(os.path.join(root, m.group(1).strip()))
            return git_dir if os.path.exists(git_dir) else None
    except OSError:
        return None
    return None


def write_compiled_files(root_path: str, output: Dict[str, Any], local_only: bool) -> Dict[str, Any]:
    """将编译产物安全落盘，并按需幂等维护 .git/info/exclude 受管区块。"""
    root = os.path.abspath(root_path)
    if not os.path.exists(root):
        raise ValueError(f"目标仓库目录不存在：{root}")

    written_paths: List[str] = []
    for file in output.get("files") or []:
        abs_path = os.path.abspath(os.path.join(root, file["relativePath"]))
        if not _is_within(root, abs_path):
            raise ValueError(f"拒绝写入仓库外部路径：{file['relativePath']}")
        os.makedirs(os.path.dirname(abs_path), exist_ok=True)
        with open(abs_path, "w", encoding="utf-8", newline="") as f:
            f.write(file["content"])
        written_paths.append(normalize_path(file["relativePath"]))

    warnings: List[str] = []
    git_dir = _resolve_git_dir(root)
    is_git_repo = git_dir is not None
    excluded_updated = False

    if local_only:
        if is_git_repo and git_dir:
            info_dir = os.path.join(git_dir, "info")
            os.makedirs(info_dir, exist_ok=True)
            exclude_path = os.path.join(info_dir, "exclude")
            existing = ""
            if os.path.exists(exclude_path):
                with open(exclude_path, "r", encoding="utf-8", newline="") as f:
                    existing = f.read()
            entries = [f"/{p}" for p in written_paths]
            nxt = apply_managed_exclude(existing, entries)
            if nxt != existing:
                with open(exclude_path, "w", encoding="utf-8", newline="") as f:
                    f.write(nxt)
            excluded_updated = True
        else:
            warnings.append("目标目录不是 Git 仓库，已跳过「仅本地生效」的 .git/info/exclude 写入")
    elif is_git_repo and git_dir:
        exclude_path = os.path.join(git_dir, "info", "exclude")
        if os.path.exists(exclude_path):
            with open(exclude_path, "r", encoding="utf-8", newline="") as f:
                existing = f.read()
            if EXCLUDE_BEGIN in existing:
                with open(exclude_path, "w", encoding="utf-8", newline="") as f:
                    f.write(apply_managed_exclude(existing, None))
                excluded_updated = True

    return {
        "writtenPaths": written_paths,
        "excludedUpdated": excluded_updated,
        "isGitRepo": is_git_repo,
        "warnings": warnings,
    }
