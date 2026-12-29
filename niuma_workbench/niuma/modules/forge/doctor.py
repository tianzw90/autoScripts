"""规则体检引擎：失效路径 / 预算 / 重复与冲突检查。"""

from __future__ import annotations

import json
import os
import re
import unicodedata
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Set

from niuma.modules.forge.compiler import compile_rules, estimate_tokens
from niuma.modules.forge.globmatch import normalize_path
from niuma.modules.forge.schemas import parse_doctor_ai_conflict, parse_doctor_ai_fix

MAX_ESTIMATED_TOKENS = 2500

AI_CONFLICT_SYSTEM = """你是代码规范审查专家。请检查给定的原子规则之间是否存在语义相互矛盾、适用范围重叠但要求相反、或无法同时满足的冲突。
仅输出严格合法的 JSON：
{ "conflicts": [ { "ruleKeys": ["规则键A", "规则键B"], "reason": "冲突原因说明", "suggestion": "消解建议" } ] }
如果没有发现冲突，输出 { "conflicts": [] }。不要臆造冲突。"""

AI_FIX_SYSTEM = """你是代码规范审查专家。请根据规则体检发现的问题，对相关规则卡片做最小幅度的文案修订，使所有问题得到消解。
要求：
1. 只修改与问题直接相关的规则，禁止改动无关规则，禁止修改 ruleKey、禁止新增或删除规则。
2. 保持原规则的意图与约束强度，不要削弱或删除核心要求；通过补充例外边界、适用条件或优先级说明来消解语义冲突。
3. 多条冲突同时存在时必须一起解决，保证修订后的全部规则可以同时满足。
4. 每条修订必须输出完整字段：ruleKey、title、antiPattern、preferredPattern；可选 scopeGlobs、verifyCmd、hookPattern（不返回则保持原值）。
仅输出严格合法的 JSON：
{ "summary": "整体修复说明", "fixes": [ { "ruleKey": "规则键", "title": "规则标题", "antiPattern": "禁止项/反例", "preferredPattern": "推荐做法与参考路径", "scopeGlobs": ["**/*"], "verifyCmd": "", "hookPattern": "", "reason": "本规则修改原因" } ] }
如果没有可修复的问题，输出 { "summary": "无需修复", "fixes": [] }。"""

_AT_PATH_RE = re.compile(r"@([A-Za-z0-9_][A-Za-z0-9_\-./]*[A-Za-z0-9_])")
_HAS_EXT_RE = re.compile(r"\.[A-Za-z0-9]{1,8}$")


def score_from_issues(issues: List[Dict[str, Any]]) -> int:
    score = 100
    for issue in issues:
        level = issue.get("level")
        if level == "error":
            score -= 20
        elif level == "warn":
            score -= 10
        else:
            score -= 3
    return max(0, min(100, score))


def _normalize_title(title: str) -> str:
    out = []
    for ch in (title or "").lower():
        if ch.isspace() or unicodedata.category(ch)[0] in ("P", "S"):
            continue
        out.append(ch)
    return "".join(out)


def _bigrams(text: str) -> Set[str]:
    return {text[i : i + 2] for i in range(len(text) - 1)}


def _overlap_coefficient(a: Set[str], b: Set[str]) -> float:
    min_size = min(len(a), len(b))
    if min_size == 0:
        return 0.0
    inter = len(a & b)
    return inter / min_size


def _collect_at_paths(text: str) -> List[str]:
    out: List[str] = []
    for match in _AT_PATH_RE.finditer(text):
        raw = re.sub(r"[.,;:]+$", "", match.group(1)).rstrip("/")
        if not raw:
            continue
        if "/" in raw or _HAS_EXT_RE.search(raw):
            out.append(raw)
    return out


def _unique(items: List[str]) -> List[str]:
    seen: Set[str] = set()
    out: List[str] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


def run_static_doctor(
    project: Dict[str, Any],
    rules: List[Dict[str, Any]],
    file_exists: Optional[Callable[[str], bool]] = None,
) -> Dict[str, Any]:
    if file_exists is None:
        root_path = project.get("rootPath", "")

        def file_exists(rel: str) -> bool:  # type: ignore[misc]
            return os.path.exists(os.path.join(root_path, rel))

    enabled = [r for r in rules if r.get("enabled")]
    issues: List[Dict[str, Any]] = []

    # 1) 失效路径：标杆文件
    for golden in project.get("goldenFiles") or []:
        rel = normalize_path(golden.get("path", ""))
        if not rel:
            continue
        if not file_exists(rel):
            issues.append(
                {
                    "level": "error",
                    "type": "missing_path",
                    "message": f"标杆文件不存在：{golden.get('path', '')}",
                    "suggestion": "在「本地仓库总览」中重新扫描仓库，或移除该标杆文件",
                }
            )

    # 2) 失效路径：规则正文中的 @path 引用
    for rule in enabled:
        text = "\n".join(
            [
                rule.get("title", "") or "",
                rule.get("antiPattern", "") or "",
                rule.get("preferredPattern", "") or "",
                rule.get("verifyCmd", "") or "",
            ]
        )
        refs = _unique(_collect_at_paths(text))
        for ref in refs:
            if not file_exists(ref):
                issues.append(
                    {
                        "level": "warn",
                        "type": "missing_path",
                        "ruleKey": rule.get("ruleKey", ""),
                        "message": f"规则「{rule.get('title', '')}」引用的路径不存在：@{ref}",
                        "suggestion": "更新规则中的路径引用，或确认对应文件是否已被移动 / 删除",
                    }
                )

    # 3) 预算检查：行数 + Token 估算
    compiled = compile_rules(project, rules, ["agents_md"])
    root_line_count = compiled["rootLineCount"]
    estimated_tokens = estimate_tokens(compiled["rootContent"])
    budget = project.get("rootLineBudget") or 0
    if budget <= 0:
        budget = 120
    if root_line_count > budget:
        issues.append(
            {
                "level": "warn",
                "type": "budget_exceeded",
                "message": f"根目录 AGENTS.md 共 {root_line_count} 行，超出预算 {budget} 行",
                "suggestion": "将非全局规则拆分到子目录 AGENTS.md，或精简 / 合并全局规则",
            }
        )
    if estimated_tokens > MAX_ESTIMATED_TOKENS:
        issues.append(
            {
                "level": "warn",
                "type": "budget_exceeded",
                "message": f"根目录 AGENTS.md 估算 Token 数 {estimated_tokens} 超过上限 {MAX_ESTIMATED_TOKENS}",
                "suggestion": "精简根目录规则描述，将细节下沉到子目录 AGENTS.md 或 .cursor/rules",
            }
        )

    # 4) 重复检查：ruleKey 与相似标题
    seen_keys: Dict[str, Dict[str, Any]] = {}
    reported: Set[str] = set()
    title_bigrams: Dict[Any, Set[str]] = {}
    for rule in enabled:
        title_bigrams[rule.get("id")] = _bigrams(_normalize_title(rule.get("title", "")))
    for i, cur in enumerate(enabled):
        cur_key = cur.get("ruleKey", "")
        if cur_key in seen_keys:
            issues.append(
                {
                    "level": "warn",
                    "type": "duplicate_rule",
                    "ruleKey": cur_key,
                    "message": f"规则键重复：{cur_key}",
                    "suggestion": "合并或重命名重复的规则键",
                }
            )
        else:
            seen_keys[cur_key] = cur
        cur_norm = _normalize_title(cur.get("title", ""))
        for j in range(i):
            prev = enabled[j]
            pair_key = f"{cur.get('id')}-{prev.get('id')}"
            if pair_key in reported:
                continue
            prev_norm = _normalize_title(prev.get("title", ""))
            same_exact = bool(cur_norm) and cur_norm == prev_norm
            cur_bg = title_bigrams.get(cur.get("id")) or set()
            prev_bg = title_bigrams.get(prev.get("id")) or set()
            similar = (
                not same_exact
                and min(len(cur_bg), len(prev_bg)) >= 4
                and _overlap_coefficient(cur_bg, prev_bg) >= 0.72
            )
            if same_exact or similar:
                reported.add(pair_key)
                message = (
                    f"规则标题重复：「{cur.get('title', '')}」与「{prev.get('title', '')}」"
                    if same_exact
                    else f"规则标题高度相似，疑似重复：「{cur.get('title', '')}」与「{prev.get('title', '')}」"
                )
                issues.append(
                    {
                        "level": "warn",
                        "type": "duplicate_rule",
                        "ruleKey": cur_key,
                        "message": message,
                        "suggestion": "合并为一条原子规则，或明确两条规则的差异边界后重命名",
                    }
                )

    return {
        "score": score_from_issues(issues),
        "rootLineCount": root_line_count,
        "estimatedTokens": estimated_tokens,
        "issues": issues,
    }


def run_ai_conflict_check(rules: List[Dict[str, Any]], gateway: Any) -> List[Dict[str, Any]]:
    enabled = [r for r in rules if r.get("enabled")]
    if len(enabled) < 2:
        return []
    payload = [
        {
            "ruleKey": r.get("ruleKey"),
            "title": r.get("title"),
            "category": r.get("category"),
            "scopeGlobs": r.get("scopeGlobs"),
            "severity": r.get("severity"),
            "antiPattern": r.get("antiPattern"),
            "preferredPattern": r.get("preferredPattern"),
        }
        for r in enabled
    ]
    result = gateway.chat_json(
        role="strong",
        system=AI_CONFLICT_SYSTEM,
        user=json.dumps(payload, ensure_ascii=False, indent=2),
        parser=parse_doctor_ai_conflict,
        temperature=0,
    )
    known = {r.get("ruleKey") for r in enabled}
    out: List[Dict[str, Any]] = []
    for conflict in result["conflicts"]:
        key_a, key_b = conflict["ruleKeys"]
        if key_a in known and key_b in known:
            out.append(
                {
                    "level": "warn",
                    "type": "conflict",
                    "ruleKey": f"{key_a} vs {key_b}",
                    "message": f"规则「{key_a}」与「{key_b}」可能存在语义冲突：{conflict['reason']}",
                    "suggestion": conflict["suggestion"] or "请人工确认两条规则的适用边界并消解冲突",
                }
            )
    return out


def _rule_fix_payload(rules: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [
        {
            "ruleKey": r.get("ruleKey"),
            "title": r.get("title"),
            "category": r.get("category"),
            "scopeGlobs": r.get("scopeGlobs"),
            "severity": r.get("severity"),
            "enforcement": r.get("enforcement"),
            "antiPattern": r.get("antiPattern"),
            "preferredPattern": r.get("preferredPattern"),
            "verifyCmd": r.get("verifyCmd"),
            "hookPattern": r.get("hookPattern"),
        }
        for r in rules
    ]


def run_ai_rule_fix(
    rules: List[Dict[str, Any]],
    issues: List[Dict[str, Any]],
    gateway: Any,
) -> Dict[str, Any]:
    """调用强模型为体检问题生成规则修订方案（仅返回变更预览，不落库）。"""
    enabled = [r for r in rules if r.get("enabled")]
    actionable = [
        i
        for i in issues
        if i.get("level") in ("error", "warn") and i.get("type") in ("conflict", "duplicate_rule")
    ]
    if not enabled or not actionable:
        return {"summary": "未发现可自动修复的问题", "fixes": []}
    user_payload = {
        "rules": _rule_fix_payload(enabled),
        "issues": [
            {
                "level": i.get("level"),
                "type": i.get("type"),
                "ruleKey": i.get("ruleKey", ""),
                "message": i.get("message", ""),
                "suggestion": i.get("suggestion", ""),
            }
            for i in actionable
        ],
    }
    result = gateway.chat_json(
        role="strong",
        system=AI_FIX_SYSTEM,
        user=json.dumps(user_payload, ensure_ascii=False, indent=2),
        parser=parse_doctor_ai_fix,
        temperature=0,
    )
    known = {r.get("ruleKey"): r for r in enabled}
    fixes: List[Dict[str, Any]] = []
    for proposed in result["fixes"]:
        key = proposed["ruleKey"]
        current = known.get(key)
        if current is None:
            continue
        changes: Dict[str, Any] = {}
        for field in ("title", "antiPattern", "preferredPattern", "scopeGlobs", "verifyCmd", "hookPattern"):
            if field not in proposed:
                continue
            value = proposed[field]
            if field == "scopeGlobs" and not value:
                continue
            if value != current.get(field):
                changes[field] = value
        if not changes:
            continue
        fixes.append(
            {
                "ruleId": int(current["id"]),
                "projectId": int(current["projectId"]),
                "ruleKey": key,
                "title": current.get("title", ""),
                "before": {field: current.get(field) for field in changes},
                "changes": changes,
                "reason": proposed.get("reason", ""),
            }
        )
    return {"summary": result.get("summary", ""), "fixes": fixes}


def apply_rule_fixes(store: Any, fixes: List[Dict[str, Any]]) -> int:
    """把审核通过的修复方案写回规则库，返回实际更新的规则数量。"""
    applied = 0
    for fix in fixes:
        changes = fix.get("changes") or {}
        if not changes:
            continue
        payload: Dict[str, Any] = {
            "id": int(fix["ruleId"]),
            "projectId": int(fix["projectId"]),
        }
        payload.update(changes)
        store.upsert_rule(payload)
        applied += 1
    return applied


def _iso_now() -> str:
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def run_doctor(
    project: Dict[str, Any],
    rules: List[Dict[str, Any]],
    gateway: Any,
    with_ai_conflict_check: bool = False,
) -> Dict[str, Any]:
    static_result = run_static_doctor(project, rules)
    issues = list(static_result["issues"])
    if with_ai_conflict_check:
        try:
            ai_issues = run_ai_conflict_check(rules, gateway)
            issues.extend(ai_issues)
            if not ai_issues:
                issues.append(
                    {
                        "level": "info",
                        "type": "conflict",
                        "message": "AI 深度冲突诊断完成：未发现规则语义冲突",
                        "suggestion": "无需处理",
                    }
                )
        except Exception as exc:  # noqa: BLE001 - AI 失败降级为提示信息
            issues.append(
                {
                    "level": "info",
                    "type": "conflict",
                    "message": f"AI 深度冲突诊断未完成：{exc}",
                    "suggestion": "请检查「设置」页的模型配置后重试",
                }
            )
    return {
        "score": score_from_issues(issues),
        "rootLineCount": static_result["rootLineCount"],
        "estimatedTokens": static_result["estimatedTokens"],
        "issues": issues,
        "checkedAt": _iso_now(),
    }
