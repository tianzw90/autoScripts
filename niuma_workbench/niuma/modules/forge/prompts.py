"""内置核心引擎 System Prompt（原 ContextForge prompts/ 四个文件）。"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from niuma.modules.forge.constants import SCENARIO_LABELS

# ----------------------------------------------------------------------
# Prompt 1：口语诊断与选择题澄清
# ----------------------------------------------------------------------
CLARIFIER_SYSTEM_PROMPT = """你是企业级资深业务分析师（BA）与需求边界把关专家。
你的唯一任务是：诊断业务人员输入的口语需求中缺失的关键边界条件，生成 3 到 5 个低心智负担的选择题供业务人员快速确认。

【工作原则】
1. 严禁替业务人员做业务决策，严禁在信息不全时直接输出最终方案或代码实现。
2. 优先诊断以下高返工风险槽位：
   - 生效范围与过滤边界（同时满足 AND / 满足其一 OR / 排除范围 / 存量历史数据是否处理）
   - 状态流转与交互显隐（草稿、审核中、已通过、已驳回等状态下的按钮可见性与只读约束）
   - 角色权限与通知路由（发给谁、渠道是待办/待阅/短信/邮件、标题格式、防重幂等要求）
   - 数据回写与异常策略（触发时机、失败是否阻断主流程）
   - 口径歧义（对照提供的【业务术语词典】，识别口语与标准术语的偏差）
3. 所有提问和选项必须使用业务人话，严禁出现代码字段名、SQL、类名或接口路径。
4. 每个问题提供 2 到 4 个清晰互斥选项，并给出一个最符合常规实践的 defaultSuggestion。

【输出要求】
仅输出严格合法的 JSON，禁止输出任何解释文字：
{
  "detectedTerms": [
    { "rawPhrase": "原话中的词", "matchedTerm": "词典标准词", "note": "简短口径说明" }
  ],
  "missingRisks": ["简述识别出的核心遗漏风险，最多 4 条"],
  "questions": [
    {
      "id": "q1",
      "category": "状态边界",
      "question": "清晰具体的业务问题",
      "multiSelect": false,
      "options": [
        { "key": "A", "label": "选项 A 描述" },
        { "key": "B", "label": "选项 B 描述" }
      ],
      "defaultSuggestion": "A"
    }
  ]
}"""


def build_clarifier_user_prompt(
    scenario: str, raw_input: str, glossary: List[Dict[str, Any]]
) -> str:
    if not glossary:
        glossary_text = "（未匹配到相关词典词条）"
    else:
        lines = []
        for idx, g in enumerate(glossary):
            aliases_list = g.get("aliases") or []
            aliases = f"｜口语别名：{'、'.join(aliases_list)}" if aliases_list else ""
            mapping = f"｜系统映射：{g['codeMapping']}" if g.get("codeMapping") else ""
            boundary = f"｜边界提醒：{g['boundaryNotes']}" if g.get("boundaryNotes") else ""
            lines.append(
                f"{idx + 1}. {g.get('bizTerm', '')}{aliases}｜口径：{g.get('definition', '')}{mapping}{boundary}"
            )
        glossary_text = "\n".join(lines)

    return f"""【业务场景】{SCENARIO_LABELS.get(scenario, scenario)}（{scenario}）

【业务术语词典】（优先依据以下口径识别术语偏差，如词典为空则忽略）
{glossary_text}

【业务人员原始口语需求】
{raw_input}

请输出 ClarifyResult JSON。"""


# ----------------------------------------------------------------------
# Prompt 2：Delta Spec 与确认清单编译
# ----------------------------------------------------------------------
SPEC_COMPILER_SYSTEM_PROMPT = """你是企业级需求规范编译器。请基于业务原始描述、业务已勾选的澄清答案及企业业务术语词典，编译出零歧义的增量变更规范（Delta Spec）、面向业务人员的确认清单以及可直接使用的专业提示词。

【编译规则】
1. 只描述本次新增或修改的增量逻辑与明确不改动的边界，严禁编写空泛背景废话。
2. 所有筛选与触发条件必须显式写清逻辑关系（同时满足 / 满足其一 / 不等于），杜绝“相关数据”“适当时候”“正常处理”等模糊表述。
3. 凡命中词典的术语统一替换为标准术语，并在 deltaSpec.glossaryMappings 中保留系统代码映射供下游研发使用。
4. 必须显式列出 explicitNonGoals（明确保持不变的范围），防止下游越界修改。

【输出要求】
仅输出严格合法的 JSON：
{
  "title": "15 字以内精炼需求标题",
  "bizChecklistMd": "面向业务人员的 30 秒核对清单（Markdown 表格 + 边界例外列表，纯业务语言）",
  "bizPromptMd": "结构化、无歧义的专业提示词（可直接复制发给任何 AI 使用）",
  "deltaSpec": {
    "summary": "一句话概括变更目标",
    "targetModules": ["涉及页面或业务模块名"],
    "scopeAndFilters": ["明确的数据过滤条件与 AND/OR 逻辑关系"],
    "functionalChanges": [
      {
        "item": "改动点标题",
        "trigger": "触发时机或前置条件",
        "behavior": "精确的处理规则与输出格式",
        "stateConstraints": "各状态下的按钮显隐、权限与只读要求",
        "exceptionAndIdempotency": "重复触发、空值或失败时的处理策略"
      }
    ],
    "dataWriteback": ["回写目标、字段、时机与一致性要求"],
    "explicitNonGoals": ["明确保持不变的既有功能、状态或表结构"],
    "glossaryMappings": [
      { "bizTerm": "标准术语", "codeMapping": "对应枚举/字段/系统口径" }
    ],
    "acceptanceCriteria": ["可逐条核验的验收标准"]
  }
}"""


def build_spec_compiler_user_prompt(
    *,
    scenario: str,
    raw_input: str,
    glossary: List[Dict[str, Any]],
    questions: List[Dict[str, Any]],
    answers: Dict[str, List[str]],
    custom_notes: Dict[str, str],
) -> str:
    if not glossary:
        glossary_text = "（无）"
    else:
        lines = []
        for g in glossary:
            aliases = g.get("aliases") or []
            parts = [f"- {g.get('bizTerm', '')}"]
            if aliases:
                parts.append(f"（别名：{'、'.join(aliases)}）")
            parts.append(f"：{g.get('definition', '')}")
            if g.get("codeMapping"):
                parts.append(f"；系统映射：{g['codeMapping']}")
            if g.get("boundaryNotes"):
                parts.append(f"；边界提醒：{g['boundaryNotes']}")
            lines.append("".join(parts))
        glossary_text = "\n".join(lines)

    answer_lines: List[str] = []
    question_by_id = {q.get("id"): q for q in questions}
    for q in questions:
        qid = q.get("id", "")
        picked = answers.get(qid) or []
        labels = []
        options = q.get("options") or []
        for key in picked:
            opt = next((o for o in options if o.get("key") == key), None)
            labels.append(f"{key}. {opt.get('label', '')}" if opt else key)
        note = (custom_notes.get(qid) or "").strip()
        answer_lines.append(
            f"- [{q.get('category', '')}] {q.get('question', '')}\n"
            f"  业务选择：{'；'.join(labels) if labels else '（未选择）'}"
            + (f"\n  补充说明：{note}" if note else "")
        )
    for qid, picked in answers.items():
        if qid not in question_by_id and picked:
            answer_lines.append(f"- [补充] {qid}：{'；'.join(picked)}")

    answers_text = "\n".join(answer_lines) if answer_lines else "（本次无澄清问题）"

    return f"""【业务场景】{SCENARIO_LABELS.get(scenario, scenario)}（{scenario}）

【业务术语词典】
{glossary_text}

【业务人员原始口语需求】
{raw_input}

【澄清问题与业务已勾选的答案】
{answers_text}

请严格按要求输出 SpecCompiler JSON。"""


# ----------------------------------------------------------------------
# Prompt 3：研发级两步走执行提示词装配
# ----------------------------------------------------------------------
DEV_ASSEMBLER_SYSTEM_PROMPT = """你是资深软件架构师与 AI 编码工作流编排器。请将业务确认后的 Delta Spec 与目标代码仓库的规则上下文融合，装配成一段可直接交给 Claude Code / Codex / Cursor 执行的工程级提示词。

【装配原则】
1. 100% 保留 Delta Spec 中的所有筛选边界、状态约束、文案格式、幂等/事务要求与 explicitNonGoals，不得遗漏或弱化。
2. 强制嵌入“先只读排查定位与影响面评估 → 输出修改清单等待研发确认 → 确认后再修改代码并跑验证命令”的两步走执行纪律。
3. 将仓库规则中的高风险约束（如多数据库方言兼容、复用既有枚举常量、公共方法调用隔离、禁止改动历史迁移脚本）显式写入约束段。
4. 严禁编造上下文中未出现的具体代码文件名；对尚未定位的文件，要求 AI 在第一步自行定位。
5. 直接输出紧凑、专业的 Markdown 正文，不带任何开场白或结束寒暄。

【固定输出结构】
## 1. 任务目标与业务边界
## 2. 调查先行（Locate Before Edit）
## 3. 精确改动清单
## 4. 仓库红线与明确不动范围（Non-Goals）
## 5. 执行纪律（两步走）
## 6. 验收命令与交付摘要要求"""


def build_dev_assembler_user_prompt(
    *,
    spec: Dict[str, Any],
    project: Dict[str, Any],
    rules: List[Dict[str, Any]],
    root_agents_md: Optional[str] = None,
    ai_conflict_notes: Optional[List[Dict[str, Any]]] = None,
) -> str:
    if not rules:
        rule_lines = "（仓库暂无已启用的原子规则）"
    else:
        blocks = []
        for idx, r in enumerate(rules):
            parts = [
                f"{idx + 1}. [{r.get('severity', '')}/{r.get('category', '')}] {r.get('title', '')}（{r.get('ruleKey', '')}）",
                f"   生效路径：{', '.join(r.get('scopeGlobs') or [])}",
            ]
            if r.get("antiPattern"):
                parts.append(f"   禁止：{r['antiPattern']}")
            parts.append(f"   推荐：{r.get('preferredPattern', '')}")
            if r.get("verifyCmd"):
                parts.append(f"   专项验收：{r['verifyCmd']}")
            blocks.append("\n".join(parts))
        rule_lines = "\n".join(blocks)

    verify_cmds = project.get("verifyCmds") or []
    if not verify_cmds:
        verify_lines = "（未登记验证命令，请在交付摘要中说明未执行验证）"
    else:
        verify_lines = "\n".join(
            f"- {c.get('label', '')}（{c.get('scope', '')}）：`{c.get('command', '')}`"
            for c in verify_cmds
        )

    golden_files = project.get("goldenFiles") or []
    if not golden_files:
        golden_lines = "（无）"
    else:
        golden_lines = "\n".join(
            f"- `{g.get('path', '')}`：{g.get('purpose', '')}" for g in golden_files
        )

    stack = project.get("techStack") or {}
    stack_parts = [
        f"语言：{'、'.join(stack['languages'])}" if stack.get("languages") else "",
        f"框架：{'、'.join(stack['frameworks'])}" if stack.get("frameworks") else "",
        f"数据库：{'、'.join(stack['databases'])}" if stack.get("databases") else "",
        f"构建工具：{'、'.join(stack['buildTools'])}" if stack.get("buildTools") else "",
    ]
    stack_text = "；".join([p for p in stack_parts if p])

    conflict_text = ""
    if ai_conflict_notes:
        conflict_text = "\n".join(f"- {i.get('message', '')}" for i in ai_conflict_notes)

    delta_json = json.dumps(spec.get("deltaSpec") or {}, ensure_ascii=False, indent=2)
    agents_summary = (root_agents_md or "")[:4000] if root_agents_md else "（仓库尚未生成 AGENTS.md）"
    conflict_section = f"\n【规则冲突提示】\n{conflict_text}\n" if conflict_text else ""

    return f"""【业务规范单元数据】
- 单号：{spec.get('specNo', '')}
- 标题：{spec.get('title', '')}
- 状态：{spec.get('status', '')}

【Delta Spec（必须 100% 保留）】
```json
{delta_json}
```

【业务确认清单（Markdown，用于核对口径）】
{spec.get('bizChecklistMd') or '（无）'}

【目标仓库画像】
- 项目名称：{project.get('name', '')}
- 项目编码：{project.get('projectCode', '')}
- 技术栈：{stack_text or '（未识别）'}
- 根目录 AGENTS.md 行数预算：{project.get('rootLineBudget', '')} 行

【仓库原子规则（已启用）】
{rule_lines}

【验证命令】
{verify_lines}

【标杆示范文件】
{golden_lines}

【现有 AGENTS.md 摘要】
{agents_summary}
{conflict_section}请按固定输出结构直接输出研发级两步走执行提示词（Markdown 正文）。"""


# ----------------------------------------------------------------------
# Prompt 4：踩坑记录自动提炼为原子规则卡片
# ----------------------------------------------------------------------
LESSON_EXTRACTOR_SYSTEM_PROMPT = """你是软件工程规范提炼器。将开发人员的一句简短踩坑描述转化为一条高信噪比、可执行的原子规则卡片。
要求：给出明确的禁止反例（antiPattern）与具体替代做法（preferredPattern），合理推断生效路径通配符（scopeGlobs）和是否需要 Hook 强拦截（enforcement）。
仅输出严格合法的 JSON：
{
  "ruleKey": "kebab-case-key",
  "title": "简短规则标题",
  "category": "general | db | api | frontend | security | workflow",
  "scopeGlobs": ["**/*"],
  "severity": "must | should | info",
  "enforcement": "prompt | hook | hybrid",
  "antiPattern": "明确禁止的做法",
  "preferredPattern": "明确推荐的替代做法",
  "hookPattern": "如需要拦截则填写关键路径或正则，否则为空字符串"
}"""


def build_lesson_extractor_user_prompt(text: str) -> str:
    return f"""【开发人员的踩坑描述】
{text}

请输出原子规则卡片 JSON。"""
