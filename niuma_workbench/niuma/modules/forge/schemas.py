"""Schema 校验（替代原 TypeScript 版 Zod）：LLM JSON 输出、交接口令 / 文件、词典导入包。"""

from __future__ import annotations

import re
import time
from typing import Any, Dict, List

SCENARIOS = ("feature_mod", "ui_interaction", "data_query", "acceptance")
CATEGORIES = ("general", "db", "api", "frontend", "security", "workflow")
SEVERITIES = ("must", "should", "info")
ENFORCEMENTS = ("prompt", "hook", "hybrid")


class SchemaError(ValueError):
    """结构校验失败。"""


def _fail(path: str, message: str) -> None:
    raise SchemaError(f"{path or '(root)'} {message}")


def _expect_object(value: Any, path: str) -> Dict[str, Any]:
    if not isinstance(value, dict):
        _fail(path, "Expected object")
    return value


def _get_str(
    raw: Dict[str, Any],
    key: str,
    path: str,
    *,
    default: str | None = None,
    required: bool = False,
    non_empty: bool = False,
) -> str:
    if key not in raw or raw[key] is None:
        if required:
            _fail(f"{path}.{key}" if path else key, "Required")
        return default if default is not None else ""
    value = raw[key]
    if not isinstance(value, str):
        _fail(f"{path}.{key}" if path else key, "Expected string")
    if non_empty and len(value) < 1:
        _fail(f"{path}.{key}" if path else key, "String must contain at least 1 character(s)")
    return value


def _get_str_list(raw: Dict[str, Any], key: str, path: str, *, default: List[str] | None = None) -> List[str]:
    if key not in raw or raw[key] is None:
        return list(default) if default is not None else []
    value = raw[key]
    if not isinstance(value, list):
        _fail(f"{path}.{key}" if path else key, "Expected array")
    result: List[str] = []
    for idx, item in enumerate(value):
        if not isinstance(item, str):
            _fail(f"{path}.{key}[{idx}]", "Expected string")
        result.append(item)
    return result


def _base36(value: int) -> str:
    digits = "0123456789abcdefghijklmnopqrstuvwxyz"
    if value <= 0:
        return "0"
    out = []
    while value > 0:
        value, rem = divmod(value, 36)
        out.append(digits[rem])
    return "".join(reversed(out))


def to_kebab_key(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.strip().lower()).strip("-")
    return s or f"rule-{_base36(int(time.time() * 1000))}"


# ----------------------------------------------------------------------
# Delta Spec
# ----------------------------------------------------------------------
def parse_delta_spec(raw: Any, path: str = "deltaSpec") -> Dict[str, Any]:
    obj = _expect_object(raw, path)

    changes_raw = obj.get("functionalChanges", [])
    if changes_raw is None:
        changes_raw = []
    if not isinstance(changes_raw, list):
        _fail(f"{path}.functionalChanges", "Expected array")
    changes: List[Dict[str, str]] = []
    for idx, item in enumerate(changes_raw):
        item_path = f"{path}.functionalChanges[{idx}]"
        entry = _expect_object(item, item_path)
        changes.append(
            {
                "item": _get_str(entry, "item", item_path),
                "trigger": _get_str(entry, "trigger", item_path),
                "behavior": _get_str(entry, "behavior", item_path),
                "stateConstraints": _get_str(entry, "stateConstraints", item_path),
                "exceptionAndIdempotency": _get_str(entry, "exceptionAndIdempotency", item_path),
            }
        )

    mappings_raw = obj.get("glossaryMappings", [])
    if mappings_raw is None:
        mappings_raw = []
    if not isinstance(mappings_raw, list):
        _fail(f"{path}.glossaryMappings", "Expected array")
    mappings: List[Dict[str, str]] = []
    for idx, item in enumerate(mappings_raw):
        item_path = f"{path}.glossaryMappings[{idx}]"
        entry = _expect_object(item, item_path)
        mappings.append(
            {
                "bizTerm": _get_str(entry, "bizTerm", item_path),
                "codeMapping": _get_str(entry, "codeMapping", item_path),
            }
        )

    return {
        "summary": _get_str(obj, "summary", path),
        "targetModules": _get_str_list(obj, "targetModules", path),
        "scopeAndFilters": _get_str_list(obj, "scopeAndFilters", path),
        "functionalChanges": changes,
        "dataWriteback": _get_str_list(obj, "dataWriteback", path),
        "explicitNonGoals": _get_str_list(obj, "explicitNonGoals", path),
        "glossaryMappings": mappings,
        "acceptanceCriteria": _get_str_list(obj, "acceptanceCriteria", path),
    }


def empty_delta_spec() -> Dict[str, Any]:
    return parse_delta_spec({})


# ----------------------------------------------------------------------
# 澄清结果（ClarifyResult）
# ----------------------------------------------------------------------
def parse_clarify_result(raw: Any) -> Dict[str, Any]:
    obj = _expect_object(raw, "")

    terms_raw = obj.get("detectedTerms", [])
    if terms_raw is None:
        terms_raw = []
    if not isinstance(terms_raw, list):
        _fail("detectedTerms", "Expected array")
    detected_terms: List[Dict[str, str]] = []
    for idx, item in enumerate(terms_raw):
        item_path = f"detectedTerms[{idx}]"
        entry = _expect_object(item, item_path)
        detected_terms.append(
            {
                "rawPhrase": _get_str(entry, "rawPhrase", item_path),
                "matchedTerm": _get_str(entry, "matchedTerm", item_path),
                "note": _get_str(entry, "note", item_path),
            }
        )

    missing_risks = _get_str_list(obj, "missingRisks", "", default=[])

    questions_raw = obj.get("questions")
    if questions_raw is None:
        _fail("questions", "Required")
    if not isinstance(questions_raw, list):
        _fail("questions", "Expected array")
    if len(questions_raw) < 1 or len(questions_raw) > 8:
        _fail("questions", "Array must contain 1 to 8 questions")
    questions: List[Dict[str, Any]] = []
    for idx, item in enumerate(questions_raw):
        q_path = f"questions[{idx}]"
        entry = _expect_object(item, q_path)
        qid = _get_str(entry, "id", q_path, required=True, non_empty=True)
        category = _get_str(entry, "category", q_path, default="通用")
        question = _get_str(entry, "question", q_path, required=True, non_empty=True)
        multi = entry.get("multiSelect", False)
        if not isinstance(multi, bool):
            _fail(f"{q_path}.multiSelect", "Expected boolean")
        options_raw = entry.get("options")
        if options_raw is None:
            _fail(f"{q_path}.options", "Required")
        if not isinstance(options_raw, list):
            _fail(f"{q_path}.options", "Expected array")
        if len(options_raw) < 2 or len(options_raw) > 6:
            _fail(f"{q_path}.options", "Array must contain 2 to 6 options")
        options: List[Dict[str, str]] = []
        for opt_idx, opt in enumerate(options_raw):
            opt_path = f"{q_path}.options[{opt_idx}]"
            opt_obj = _expect_object(opt, opt_path)
            options.append(
                {
                    "key": _get_str(opt_obj, "key", opt_path, required=True, non_empty=True),
                    "label": _get_str(opt_obj, "label", opt_path, required=True, non_empty=True),
                }
            )
        normalized: Dict[str, Any] = {
            "id": qid,
            "category": category,
            "question": question,
            "multiSelect": multi,
            "options": options,
        }
        suggestion = entry.get("defaultSuggestion")
        if suggestion is not None:
            if not isinstance(suggestion, str):
                _fail(f"{q_path}.defaultSuggestion", "Expected string")
            normalized["defaultSuggestion"] = suggestion
        questions.append(normalized)

    return {
        "detectedTerms": detected_terms,
        "missingRisks": missing_risks,
        "questions": questions,
    }


# ----------------------------------------------------------------------
# Spec 编译输出
# ----------------------------------------------------------------------
def parse_spec_compiler_output(raw: Any) -> Dict[str, Any]:
    obj = _expect_object(raw, "")
    title = _get_str(obj, "title", "", required=True, non_empty=True)
    checklist = _get_str(obj, "bizChecklistMd", "")
    prompt = _get_str(obj, "bizPromptMd", "")
    if "deltaSpec" not in obj or obj["deltaSpec"] is None:
        _fail("deltaSpec", "Required")
    delta_spec = parse_delta_spec(obj["deltaSpec"], "deltaSpec")
    return {
        "title": title,
        "bizChecklistMd": checklist,
        "bizPromptMd": prompt,
        "deltaSpec": delta_spec,
    }


# ----------------------------------------------------------------------
# 踩坑提炼输出
# ----------------------------------------------------------------------
def parse_lesson_output(raw: Any) -> Dict[str, Any]:
    obj = _expect_object(raw, "")
    rule_key_raw = _get_str(obj, "ruleKey", "", required=True)
    title = _get_str(obj, "title", "", required=True, non_empty=True)

    category = obj.get("category")
    if category not in CATEGORIES:
        category = "general"
    severity = obj.get("severity")
    if severity not in SEVERITIES:
        severity = "must"
    enforcement = obj.get("enforcement")
    if enforcement not in ENFORCEMENTS:
        enforcement = "prompt"

    scope_globs = _get_str_list(obj, "scopeGlobs", "", default=["**/*"])
    if "scopeGlobs" in obj and obj["scopeGlobs"] is None:
        scope_globs = ["**/*"]

    return {
        "ruleKey": to_kebab_key(rule_key_raw),
        "title": title,
        "category": category,
        "scopeGlobs": scope_globs,
        "severity": severity,
        "enforcement": enforcement,
        "antiPattern": _get_str(obj, "antiPattern", ""),
        "preferredPattern": _get_str(obj, "preferredPattern", ""),
        "hookPattern": _get_str(obj, "hookPattern", ""),
    }


# ----------------------------------------------------------------------
# AI 冲突诊断输出
# ----------------------------------------------------------------------
def parse_doctor_ai_conflict(raw: Any) -> Dict[str, Any]:
    obj = _expect_object(raw, "")
    conflicts_raw = obj.get("conflicts", [])
    if conflicts_raw is None:
        conflicts_raw = []
    if not isinstance(conflicts_raw, list):
        _fail("conflicts", "Expected array")
    conflicts: List[Dict[str, Any]] = []
    for idx, item in enumerate(conflicts_raw):
        c_path = f"conflicts[{idx}]"
        entry = _expect_object(item, c_path)
        keys = entry.get("ruleKeys")
        if (
            not isinstance(keys, (list, tuple))
            or len(keys) != 2
            or not all(isinstance(k, str) for k in keys)
        ):
            _fail(f"{c_path}.ruleKeys", "Expected tuple of two strings")
        conflicts.append(
            {
                "ruleKeys": (keys[0], keys[1]),
                "reason": _get_str(entry, "reason", c_path),
                "suggestion": _get_str(entry, "suggestion", c_path),
            }
        )
    return {"conflicts": conflicts}


# ----------------------------------------------------------------------
# AI 自动修复输出
# ----------------------------------------------------------------------
def parse_doctor_ai_fix(raw: Any) -> Dict[str, Any]:
    obj = _expect_object(raw, "")
    summary = _get_str(obj, "summary", "")
    fixes_raw = obj.get("fixes", [])
    if fixes_raw is None:
        fixes_raw = []
    if not isinstance(fixes_raw, list):
        _fail("fixes", "Expected array")
    fixes: List[Dict[str, Any]] = []
    for idx, item in enumerate(fixes_raw):
        f_path = f"fixes[{idx}]"
        entry = _expect_object(item, f_path)
        rule_key = _get_str(entry, "ruleKey", f_path, required=True, non_empty=True).strip()
        title = _get_str(entry, "title", f_path, required=True, non_empty=True)
        preferred = _get_str(entry, "preferredPattern", f_path, required=True, non_empty=True)
        if not rule_key:
            _fail(f"{f_path}.ruleKey", "String must contain at least 1 character(s)")
        if not title.strip():
            _fail(f"{f_path}.title", "String must contain at least 1 character(s)")
        if not preferred.strip():
            _fail(f"{f_path}.preferredPattern", "String must contain at least 1 character(s)")
        fix: Dict[str, Any] = {
            "ruleKey": rule_key,
            "title": title,
            "antiPattern": _get_str(entry, "antiPattern", f_path, required=True),
            "preferredPattern": preferred,
            "reason": _get_str(entry, "reason", f_path),
        }
        if "scopeGlobs" in entry and entry["scopeGlobs"] is not None:
            fix["scopeGlobs"] = _get_str_list(entry, "scopeGlobs", f_path)
        for optional_key in ("verifyCmd", "hookPattern"):
            if optional_key in entry and entry[optional_key] is not None:
                fix[optional_key] = _get_str(entry, optional_key, f_path)
        fixes.append(fix)
    return {"summary": summary, "fixes": fixes}


# ----------------------------------------------------------------------
# 交接包 .cfspec.json
# ----------------------------------------------------------------------
def parse_transfer_packet(raw: Any) -> Dict[str, Any]:
    obj = _expect_object(raw, "")
    fmt = obj.get("format")
    if fmt != "cfspec":
        _fail("format", "Invalid literal value, expected \"cfspec\"")
    version = obj.get("version")
    if version != 1 or isinstance(version, bool):
        _fail("version", "Invalid literal value, expected 1")
    spec_no = _get_str(obj, "specNo", "", required=True, non_empty=True)
    title = _get_str(obj, "title", "", required=True, non_empty=True)
    scenario = obj.get("scenario")
    if scenario not in SCENARIOS:
        _fail("scenario", "Invalid enum value")
    if "deltaSpec" not in obj or obj["deltaSpec"] is None:
        _fail("deltaSpec", "Required")
    delta_spec = parse_delta_spec(obj["deltaSpec"], "deltaSpec")

    mappings_raw = obj.get("glossaryMappings", [])
    if mappings_raw is None:
        mappings_raw = []
    if not isinstance(mappings_raw, list):
        _fail("glossaryMappings", "Expected array")
    mappings: List[Dict[str, str]] = []
    for idx, item in enumerate(mappings_raw):
        m_path = f"glossaryMappings[{idx}]"
        entry = _expect_object(item, m_path)
        mappings.append(
            {
                "bizTerm": _get_str(entry, "bizTerm", m_path),
                "codeMapping": _get_str(entry, "codeMapping", m_path),
            }
        )

    return {
        "format": "cfspec",
        "version": 1,
        "specNo": spec_no,
        "title": title,
        "scenario": scenario,
        "exportedAt": _get_str(obj, "exportedAt", ""),
        "rawInput": _get_str(obj, "rawInput", ""),
        "bizChecklistMd": _get_str(obj, "bizChecklistMd", ""),
        "deltaSpec": delta_spec,
        "bizPromptMd": _get_str(obj, "bizPromptMd", ""),
        "glossaryMappings": mappings,
    }


# ----------------------------------------------------------------------
# 业务词典导入包
# ----------------------------------------------------------------------
def parse_glossary_import(raw: Any) -> List[Dict[str, Any]]:
    if not isinstance(raw, list):
        _fail("", "Expected array")
    items: List[Dict[str, Any]] = []
    for idx, item in enumerate(raw):
        item_path = f"[{idx}]"
        entry = _expect_object(item, item_path)
        items.append(
            {
                "bizTerm": _get_str(entry, "bizTerm", item_path, required=True, non_empty=True),
                "aliases": _get_str_list(entry, "aliases", item_path, default=[]),
                "definition": _get_str(entry, "definition", item_path),
                "codeMapping": _get_str(entry, "codeMapping", item_path),
                "boundaryNotes": _get_str(entry, "boundaryNotes", item_path),
            }
        )
    return items
