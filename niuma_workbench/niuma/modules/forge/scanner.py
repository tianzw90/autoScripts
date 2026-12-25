"""本地仓库确定性静态扫描器：纯本地读取元数据与依赖声明，不上传源代码正文。"""

from __future__ import annotations

import json
import os
import re
from typing import Any, Dict, List, Optional, Set

IGNORED_DIRS: Set[str] = {
    ".git",
    "node_modules",
    "target",
    "build",
    "dist",
    ".idea",
    ".vscode",
    "__pycache__",
    ".venv",
    "out",
    "release",
    "coverage",
    ".next",
    ".nuxt",
    ".gradle",
    ".cache",
}

MAX_DEPTH = 8
MAX_FILES = 4000
MAX_TEXT_BYTES = 400 * 1024

CODE_EXTENSIONS = {
    ".java",
    ".kt",
    ".ts",
    ".tsx",
    ".js",
    ".jsx",
    ".vue",
    ".py",
    ".go",
    ".cs",
}


def _add_unique(arr: List[str], value: str) -> None:
    if value and value not in arr:
        arr.append(value)


def _read_text_safe(file_path: str, max_bytes: int = MAX_TEXT_BYTES) -> Optional[str]:
    try:
        if not os.path.isfile(file_path):
            return None
        if os.path.getsize(file_path) > max_bytes * 4:
            return None
        with open(file_path, "r", encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return None


def _walk_repo(root: str) -> Dict[str, Any]:
    files: List[str] = []
    dirs: List[str] = []
    file_count = 0
    truncated = False
    queue: List[tuple] = [(root, "", 0)]
    head = 0
    while head < len(queue):
        abs_dir, rel_dir, depth = queue[head]
        head += 1
        try:
            entries = list(os.scandir(abs_dir))
        except OSError:
            continue
        for entry in entries:
            rel = f"{rel_dir}/{entry.name}" if rel_dir else entry.name
            try:
                is_dir = entry.is_dir(follow_symlinks=False)
                is_file = entry.is_file(follow_symlinks=False)
            except OSError:
                continue
            if is_dir:
                if entry.name in IGNORED_DIRS:
                    continue
                if depth >= MAX_DEPTH:
                    continue
                dirs.append(rel)
                queue.append((os.path.join(abs_dir, entry.name), rel, depth + 1))
            elif is_file:
                file_count += 1
                if len(files) < MAX_FILES:
                    files.append(rel)
                else:
                    truncated = True
    return {"files": files, "dirs": dirs, "fileCount": file_count, "truncated": truncated}


def _detect_maven(root: str, stack: Dict[str, List[str]], verify_cmds: List[Dict[str, str]]) -> bool:
    text = _read_text_safe(os.path.join(root, "pom.xml"))
    if text is None:
        return False
    _add_unique(stack["languages"], "Java")
    _add_unique(stack["buildTools"], "Maven")
    lower = text.lower()
    artifact_ids = [m.group(1).lower() for m in re.finditer(r"<artifactId>\s*([^<\s]+)\s*</artifactId>", text)]

    def has(keyword: str) -> bool:
        return any(keyword in a for a in artifact_ids) or keyword in lower

    if has("spring-boot"):
        _add_unique(stack["frameworks"], "Spring Boot")
    if has("mybatis-plus"):
        _add_unique(stack["frameworks"], "MyBatis-Plus")
    elif has("mybatis"):
        _add_unique(stack["frameworks"], "MyBatis")
    if has("dmjdbcdriver") or has("com.dameng") or has("dm8"):
        _add_unique(stack["databases"], "达梦 DM")
    if has("mysql"):
        _add_unique(stack["databases"], "MySQL")
    if has("postgresql"):
        _add_unique(stack["databases"], "PostgreSQL")
    if has("redis"):
        _add_unique(stack["databases"], "Redis")
    if has("activiti"):
        _add_unique(stack["frameworks"], "Activiti")

    verify_cmds.append({"label": "后端编译", "command": "mvn compile -DskipTests", "scope": "backend"})
    verify_cmds.append(
        {"label": "后端测试（指定测试类）", "command": "mvn test -Dtest=<目标测试类>", "scope": "backend"}
    )
    return True


def _detect_node(root: str, stack: Dict[str, List[str]], verify_cmds: List[Dict[str, str]]) -> bool:
    text = _read_text_safe(os.path.join(root, "package.json"))
    if text is None:
        return False
    try:
        pkg = json.loads(text)
    except ValueError:
        return False
    if not isinstance(pkg, dict):
        return False
    deps = {}
    for key in ("dependencies", "devDependencies"):
        value = pkg.get(key)
        if isinstance(value, dict):
            deps.update(value)
    dep_names = [str(d).lower() for d in deps.keys()]

    def has_dep(name: str) -> bool:
        return name in dep_names

    _add_unique(stack["languages"], "JavaScript")
    if has_dep("typescript"):
        _add_unique(stack["languages"], "TypeScript")
    _add_unique(stack["buildTools"], "npm")
    if has_dep("vite"):
        _add_unique(stack["buildTools"], "Vite")
    if has_dep("webpack"):
        _add_unique(stack["buildTools"], "Webpack")
    if has_dep("vue"):
        _add_unique(stack["frameworks"], "Vue")
    if has_dep("react"):
        _add_unique(stack["frameworks"], "React")
    if has_dep("element-plus"):
        _add_unique(stack["frameworks"], "Element Plus")
    if has_dep("antd") or has_dep("ant-design-vue"):
        _add_unique(stack["frameworks"], "Ant Design")
    if has_dep("tailwindcss"):
        _add_unique(stack["frameworks"], "Tailwind CSS")

    scripts = pkg.get("scripts") if isinstance(pkg.get("scripts"), dict) else {}
    for key in ("lint", "typecheck", "test", "build"):
        value = scripts.get(key)
        if isinstance(value, str) and value.strip():
            verify_cmds.append({"label": f"前端 {key}", "command": f"npm run {key}", "scope": "frontend"})
    return True


def _detect_python(root: str, stack: Dict[str, List[str]], verify_cmds: List[Dict[str, str]]) -> bool:
    pyproject = _read_text_safe(os.path.join(root, "pyproject.toml"))
    requirements = _read_text_safe(os.path.join(root, "requirements.txt"))
    if pyproject is None and requirements is None:
        return False
    lower = f"{pyproject or ''}\n{requirements or ''}".lower()
    _add_unique(stack["languages"], "Python")
    _add_unique(stack["buildTools"], "Poetry" if (pyproject is not None and "[tool.poetry]" in lower) else "pip")
    if "fastapi" in lower:
        _add_unique(stack["frameworks"], "FastAPI")
    if "django" in lower:
        _add_unique(stack["frameworks"], "Django")
    if "pytest" in lower:
        _add_unique(stack["buildTools"], "Pytest")
    verify_cmds.append({"label": "Python 测试", "command": "pytest -q", "scope": "backend"})
    verify_cmds.append({"label": "Python 全量测试（模块方式）", "command": "python -m pytest", "scope": "backend"})
    return True


def detect_structure(dirs: List[str]) -> Dict[str, Any]:
    structure: Dict[str, Any] = {
        "hasDbMigration": False,
        "hasSqlDir": False,
        "hasEnumsDir": False,
        "hasControllersDir": False,
        "hasServicesDir": False,
        "hasViewsDir": False,
        "foundDirs": [],
        "fileCount": 0,
        "sampledFiles": 0,
    }
    for dir_path in dirs:
        base = dir_path.split("/")[-1]
        matched = False
        if re.search(r"(^|/)db/migrations?$", dir_path, re.I) or re.search(r"(^|/)migrations?$", dir_path, re.I):
            structure["hasDbMigration"] = True
            matched = True
        if re.match(r"^sql$", base, re.I):
            structure["hasSqlDir"] = True
            matched = True
        if re.match(r"^(enums?|constants?)$", base, re.I):
            structure["hasEnumsDir"] = True
            matched = True
        if re.match(r"^controllers?$", base, re.I):
            structure["hasControllersDir"] = True
            matched = True
        if re.match(r"^services?$", base, re.I):
            structure["hasServicesDir"] = True
            matched = True
        if re.match(r"^(views?|pages?)$", base, re.I):
            structure["hasViewsDir"] = True
            matched = True
        if matched and len(structure["foundDirs"]) < 12:
            structure["foundDirs"].append(dir_path)
    return structure


def _describe_file(rel: str) -> str:
    lower = rel.lower()
    if lower.endswith(".vue"):
        return "页面/组件实现示范"
    if "/controller" in lower:
        return "控制器/接口入口示范"
    if "/service" in lower:
        return "业务服务层示范"
    if re.search(r"enum|constant", lower):
        return "枚举/常量定义示范"
    if re.search(r"/(views?|pages?)/", lower):
        return "页面实现示范"
    if lower.endswith(".ts") or lower.endswith(".tsx"):
        return "TypeScript 模块实现示范"
    if lower.endswith(".py"):
        return "Python 模块实现示范"
    return "代表性代码文件"


def pick_golden_files(root: str, files: List[str]) -> List[Dict[str, str]]:
    candidates: List[Dict[str, Any]] = []
    for rel in files:
        ext = os.path.splitext(rel)[1].lower()
        if ext not in CODE_EXTENSIONS:
            continue
        if re.search(r"(^|/)(tests?|__tests__|spec)/", rel, re.I):
            continue
        if re.search(r"\.(test|spec)\.[a-z]+$", rel, re.I) or re.search(r"Tests?\.(java|kt|cs)$", rel):
            continue
        full = os.path.join(root, rel)
        try:
            size = os.path.getsize(full)
        except OSError:
            continue
        if size < 500 or size > MAX_TEXT_BYTES:
            continue
        text = _read_text_safe(full)
        if text is None:
            continue
        lines = len(text.split("\n"))
        if lines < 50 or lines > 300:
            continue
        score = -abs(lines - 150)
        if re.search(r"(controller|service|views?|pages?|components?|api|modules?|enums?)", rel, re.I):
            score += 40
        if ext in (".vue", ".tsx"):
            score += 10
        candidates.append({"path": rel, "score": score})
    candidates.sort(key=lambda c: (-c["score"], c["path"]))
    picked: List[Dict[str, str]] = []
    per_dir: Dict[str, int] = {}
    for candidate in candidates:
        parts = candidate["path"].split("/")[:-1]
        directory = "/".join(parts) or "."
        count = per_dir.get(directory, 0)
        if count >= 2:
            continue
        per_dir[directory] = count + 1
        picked.append({"path": candidate["path"], "purpose": _describe_file(candidate["path"])})
        if len(picked) >= 6:
            break
    picked.sort(key=lambda g: g["path"])
    return picked


def build_draft_rules(
    stack: Dict[str, List[str]],
    structure: Dict[str, Any],
    verify_cmds: List[Dict[str, str]],
    project_name: str,
) -> List[Dict[str, Any]]:
    base: List[Dict[str, Any]] = []
    if verify_cmds:
        base.append(
            {
                "ruleKey": "verify-before-deliver",
                "title": "交付前必须运行验证命令",
                "category": "workflow",
                "scopeGlobs": ["**/*"],
                "severity": "must",
                "enforcement": "prompt",
                "antiPattern": "修改代码后不运行任何构建、类型检查或测试命令就直接交付结果。",
                "preferredPattern": (
                    "完成修改后至少运行以下验证命令，并在交付摘要中如实说明执行结果："
                    + "；".join(c["command"] for c in verify_cmds)
                ),
                "verifyCmd": verify_cmds[0]["command"],
                "source": "scan",
            }
        )
    base.append(
        {
            "ruleKey": "no-unsolicited-refactor",
            "title": "只做任务范围内的最小改动",
            "category": "workflow",
            "scopeGlobs": ["**/*"],
            "severity": "must",
            "enforcement": "prompt",
            "antiPattern": "顺手重构与本次需求无关的代码、改动无关文件或调整目录结构。",
            "preferredPattern": "先只读排查并输出修改清单等待确认，只修改与需求直接相关的文件；发现的额外问题仅在交付摘要中提示。",
            "source": "scan",
        }
    )

    extras: List[Dict[str, Any]] = []
    if structure.get("hasDbMigration") or structure.get("hasSqlDir"):
        extras.append(
            {
                "ruleKey": "no-edit-history-migration",
                "title": "禁止修改历史迁移脚本",
                "category": "db",
                "scopeGlobs": (
                    ["**/db/migration/**", "**/sql/**"]
                    if structure.get("hasDbMigration")
                    else ["**/sql/**"]
                ),
                "severity": "must",
                "enforcement": "prompt",
                "antiPattern": "直接修改已经提交过的历史数据库迁移/升级脚本或历史 SQL 脚本。",
                "preferredPattern": "新增一个迁移脚本文件描述本次增量变更，保持历史脚本只读；涉及表结构变更时先确认迁移链路。",
                "source": "scan",
            }
        )
    databases = stack.get("databases") or []
    has_multi_db = "达梦 DM" in databases or len(databases) >= 2
    if has_multi_db or re.search(r"mybatis", ",".join(stack.get("frameworks") or []), re.I):
        extras.append(
            {
                "ruleKey": "db-dialect-compat",
                "title": "数据库多方言兼容写法",
                "category": "db",
                "scopeGlobs": ["**/*"],
                "severity": "must",
                "enforcement": "prompt",
                "antiPattern": "在 SQL 或 Mapper 中直接使用某一种数据库的专有函数或语法（如 MySQL 的 GROUP_CONCAT、IFNULL、LIMIT 分页）。",
                "preferredPattern": (
                    "优先使用目标数据库方言均兼容的标准 SQL 或 MyBatis 方言适配写法；使用聚合拼接等函数前先确认达梦 DM 是否支持对应语法。"
                    if "达梦 DM" in databases
                    else "优先使用标准 SQL 或 ORM 提供的数据库无关写法，禁止绑定单一数据库专有语法。"
                ),
                "source": "scan",
            }
        )
    if structure.get("hasEnumsDir"):
        enum_dirs = [d for d in structure.get("foundDirs") or [] if re.search(r"enum|constant", d, re.I)][:3]
        extras.append(
            {
                "ruleKey": "reuse-existing-enum",
                "title": "复用既有枚举与常量定义",
                "category": "general",
                "scopeGlobs": ["**/*"],
                "severity": "should",
                "enforcement": "prompt",
                "antiPattern": "在业务代码中硬编码魔法值、状态码，或重复定义已有枚举/常量。",
                "preferredPattern": (
                    f"引用项目现有枚举/常量目录中的定义（{'、'.join(enum_dirs) or 'enums'}），"
                    "禁止在业务代码中散落魔法值。"
                ),
                "source": "scan",
            }
        )
    frameworks = stack.get("frameworks") or []
    has_frontend = any(f in ("Vue", "React") for f in frameworks)
    if has_frontend:
        ui_libs = [
            f
            for f in frameworks
            if f in ("Vue", "React", "Element Plus", "Ant Design", "Tailwind CSS")
        ]
        extras.append(
            {
                "ruleKey": "frontend-keep-conventions",
                "title": "前端改动保持既有组件规范与类型安全",
                "category": "frontend",
                "scopeGlobs": ["**/*.vue", "**/*.ts", "**/*.tsx", "**/*.js"],
                "severity": "should",
                "enforcement": "prompt",
                "antiPattern": "绕过项目既有 UI 组件库与公共组件手写重复样式，或使用 any 规避类型检查。",
                "preferredPattern": f"复用既有组件与样式体系（{'、'.join(ui_libs)}），保持严格类型，不引入未使用的新依赖。",
                "source": "scan",
            }
        )
    if structure.get("hasControllersDir") and structure.get("hasServicesDir"):
        extras.append(
            {
                "ruleKey": "layer-boundary",
                "title": "Controller 与 Service 职责分离",
                "category": "api",
                "scopeGlobs": ["**/*"],
                "severity": "should",
                "enforcement": "prompt",
                "antiPattern": "在 Controller 中直接编写业务逻辑、拼接 SQL 或直接操作数据库。",
                "preferredPattern": f"Controller 只负责参数校验、权限判断与结果包装，业务逻辑下沉到 Service 层（项目：{project_name}）。",
                "source": "scan",
            }
        )
    return (base + extras)[:6]


def scan_repository(root_path: str) -> Dict[str, Any]:
    root = (root_path or "").strip()
    if not root:
        raise ValueError("仓库路径不能为空")
    if not os.path.exists(root):
        raise ValueError(f"目录不存在：{root}")
    if not os.path.isdir(root):
        raise ValueError(f"路径不是文件夹：{root}")

    walk = _walk_repo(root)
    files: List[str] = walk["files"]
    dirs: List[str] = walk["dirs"]
    file_count: int = walk["fileCount"]
    truncated: bool = walk["truncated"]

    stack: Dict[str, List[str]] = {"languages": [], "frameworks": [], "databases": [], "buildTools": []}
    verify_cmds: List[Dict[str, str]] = []
    warnings: List[str] = []

    has_maven = _detect_maven(root, stack, verify_cmds)
    has_node = _detect_node(root, stack, verify_cmds)
    has_python = _detect_python(root, stack, verify_cmds)
    if not has_maven and not has_node and not has_python:
        warnings.append("未在根目录发现 pom.xml / package.json / pyproject.toml / requirements.txt，仅完成基础结构扫描")
    if truncated:
        warnings.append(f"仓库文件数量超过 {MAX_FILES}，本次扫描仅覆盖前 {MAX_FILES} 个文件")

    structure = detect_structure(dirs)
    structure["fileCount"] = file_count
    structure["sampledFiles"] = len(files)

    golden_files = pick_golden_files(root, files)
    if not golden_files:
        warnings.append("未找到 50–300 行的合适标杆文件候选，可在界面中手动补录")

    parts = [p for p in re.split(r"[\\/]", root) if p]
    project_name = parts[-1] if parts else "project"
    draft_rules = build_draft_rules(stack, structure, verify_cmds, project_name)

    return {
        "rootPath": root,
        "techStack": stack,
        "verifyCmds": verify_cmds,
        "goldenFiles": golden_files,
        "structure": structure,
        "draftRules": draft_rules,
        "warnings": warnings,
    }
