"""业务转译引擎：口语澄清 -> Spec 编译 -> 定稿交接 -> 研发提示词装配。"""

from __future__ import annotations

import os
import random
import re
import string
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from niuma.modules.forge import prompts
from niuma.modules.forge.compiler import compile_rules
from niuma.modules.forge.llm import LlmGateway
from niuma.modules.forge.schemas import (
    parse_clarify_result,
    parse_lesson_output,
    parse_spec_compiler_output,
)
from niuma.modules.forge.store import ForgeStore
from niuma.modules.forge.transfer import (
    build_transfer_packet,
    decode_transfer_token,
    encode_transfer_token,
    parse_transfer_file,
    serialize_packet,
)


def _bigram_set(text: str) -> set:
    return {text[i : i + 2] for i in range(len(text) - 1)}


def _base36(value: int) -> str:
    digits = "0123456789abcdefghijklmnopqrstuvwxyz"
    if value <= 0:
        return "0"
    out = []
    while value > 0:
        value, rem = divmod(value, 36)
        out.append(digits[rem])
    return "".join(reversed(out))


def recall_glossary(
    store: ForgeStore, raw_input: str, project_id: Optional[int] = None, limit: int = 15
) -> List[Dict[str, Any]]:
    """通过关键词与别名匹配，从业务词典召回 Top N 相关词条（全局 + 绑定项目）。"""
    entries = store.list_glossary(project_id)
    lower_input = (raw_input or "").lower()
    input_bigrams = _bigram_set(lower_input)
    scored: List[Tuple[float, Dict[str, Any]]] = []
    for entry in entries:
        score: float = 0.0
        terms = [entry["bizTerm"], *(entry.get("aliases") or [])]
        for term in [t for t in terms if t and t.strip()]:
            t = term.lower()
            if t in lower_input:
                score += 4 if len(t) >= 2 else 2
            if len(t) >= 2:
                overlap = len(_bigram_set(t) & input_bigrams)
                score += min(2, overlap * 0.5)
        for alias in entry.get("aliases") or []:
            parts = [p for p in re.split(r"[、,，/\s]+", alias) if p]
            for part in parts:
                if len(part) >= 2 and part.lower() in lower_input:
                    score += 2
        if score > 0:
            scored.append((score, entry))
    scored.sort(key=lambda pair: (-pair[0], pair[1]["bizTerm"]))
    return [entry for _, entry in scored[:limit]]


class BizEngine:
    """业务引擎：依赖 ForgeStore 与 LlmGateway。"""

    def __init__(self, store: ForgeStore, gateway: Optional[LlmGateway] = None) -> None:
        self.store = store
        self.gateway = gateway or LlmGateway(store)

    # ------------------------------------------------------------------
    # 澄清
    # ------------------------------------------------------------------
    def recall_glossary(
        self, raw_input: str, project_id: Optional[int] = None, limit: int = 15
    ) -> List[Dict[str, Any]]:
        return recall_glossary(self.store, raw_input, project_id, limit)

    def clarify(
        self, project_id: Optional[int], scenario: str, raw_input: str
    ) -> Dict[str, Any]:
        raw = (raw_input or "").strip()
        if not raw:
            raise ValueError("请输入业务口语需求")
        if len(raw) < 4:
            raise ValueError("需求描述太短，请至少输入一句完整的话")
        matched = self.recall_glossary(raw, project_id)
        result = self.gateway.chat_json(
            role="fast",
            system=prompts.CLARIFIER_SYSTEM_PROMPT,
            user=prompts.build_clarifier_user_prompt(scenario, raw, matched),
            parser=parse_clarify_result,
        )
        seen = set()
        for idx, q in enumerate(result["questions"]):
            if not q.get("id") or q["id"] in seen:
                q["id"] = f"q{idx + 1}"
            seen.add(q["id"])

        suffix = "".join(random.choices(string.ascii_lowercase + string.digits, k=4))
        temp_no = f"DRAFT-{_base36(int(time.time() * 1000))}-{suffix}"
        spec = self.store.create_spec(
            {
                "specNo": temp_no,
                "projectId": project_id,
                "title": raw[:20],
                "scenario": scenario,
                "rawInput": raw,
                "matchedGlossary": matched,
                "clarifyQuestions": result["questions"],
                "status": "draft",
            }
        )
        return {"specId": spec["id"], "result": result}

    # ------------------------------------------------------------------
    # 编译与定稿
    # ------------------------------------------------------------------
    def compile_spec(
        self,
        spec_id: int,
        answers: Dict[str, List[str]],
        custom_notes: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Any]:
        spec = self.store.get_spec(spec_id)
        if not spec:
            raise ValueError("业务规范单不存在")
        notes = custom_notes or {}
        output = self.gateway.chat_json(
            role="strong",
            system=prompts.SPEC_COMPILER_SYSTEM_PROMPT,
            user=prompts.build_spec_compiler_user_prompt(
                scenario=spec["scenario"],
                raw_input=spec["rawInput"],
                glossary=spec["matchedGlossary"],
                questions=spec["clarifyQuestions"],
                answers=answers,
                custom_notes=notes,
            ),
            parser=parse_spec_compiler_output,
        )
        return self.store.update_spec(
            spec["id"],
            {
                "title": output["title"].strip()[:40] or spec["title"],
                "bizChecklistMd": output["bizChecklistMd"],
                "deltaSpec": output["deltaSpec"],
                "bizPromptMd": output["bizPromptMd"],
                "clarifyAnswers": {"answers": answers, "customNotes": notes},
                "status": "clarified",
            },
        )

    def confirm_spec(self, spec_id: int) -> Dict[str, Any]:
        spec = self.store.get_spec(spec_id)
        if not spec:
            raise ValueError("业务规范单不存在")
        if spec["status"] == "confirmed":
            return spec
        if spec["status"] == "draft":
            raise ValueError("请先完成澄清编译后再确认定稿")
        spec_no = spec["specNo"] if spec["specNo"].startswith("REQ-") else self.store.next_spec_no()
        return self.store.update_spec(spec_id, {"specNo": spec_no, "status": "confirmed"})

    # ------------------------------------------------------------------
    # 研发提示词装配
    # ------------------------------------------------------------------
    def assemble_dev_prompt(self, spec_id: int, project_id: int) -> Dict[str, Any]:
        spec = self.store.get_spec(spec_id)
        if not spec:
            raise ValueError("业务规范单不存在")
        if spec["status"] == "draft":
            raise ValueError("该业务规范单尚未完成澄清编译，无法装配研发提示词")
        project = self.store.get_project(project_id)
        if not project:
            raise ValueError("目标项目不存在，请先在「本地仓库总览」绑定本地仓库")
        if not os.path.exists(project["rootPath"]):
            raise ValueError(f"目标仓库目录不存在：{project['rootPath']}")

        all_rules = self.store.list_rules(project["id"])
        enabled_rules = [r for r in all_rules if r["enabled"]]
        compiled = compile_rules(project, all_rules, ["agents_md"])

        dev_prompt_md = self.gateway.chat_completion_stream(
            [
                {"role": "system", "content": prompts.DEV_ASSEMBLER_SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": prompts.build_dev_assembler_user_prompt(
                        spec=spec,
                        project=project,
                        rules=enabled_rules,
                        root_agents_md=compiled["rootContent"],
                    ),
                },
            ],
            role="strong",
        ).strip()
        if not dev_prompt_md:
            raise ValueError("模型返回了空的研发提示词，请检查模型配置后重试")
        self.store.update_spec(spec["id"], {"devPromptMd": dev_prompt_md})
        return {
            "devPromptMd": dev_prompt_md,
            "specNo": spec["specNo"],
            "projectCode": project["projectCode"],
        }

    # ------------------------------------------------------------------
    # 踩坑提炼
    # ------------------------------------------------------------------
    def extract_lesson(self, project_id: int, text: str) -> Dict[str, Any]:
        project = self.store.get_project(project_id)
        if not project:
            raise ValueError("项目不存在")
        clean = (text or "").strip()
        if not clean:
            raise ValueError("请输入踩坑描述")
        out = self.gateway.chat_json(
            role="fast",
            system=prompts.LESSON_EXTRACTOR_SYSTEM_PROMPT,
            user=prompts.build_lesson_extractor_user_prompt(clean),
            parser=parse_lesson_output,
        )
        return {
            "ruleKey": out["ruleKey"],
            "title": out["title"],
            "category": out["category"],
            "scopeGlobs": out["scopeGlobs"] if out["scopeGlobs"] else ["**/*"],
            "severity": out["severity"],
            "enforcement": out["enforcement"],
            "antiPattern": out["antiPattern"],
            "preferredPattern": out["preferredPattern"] or clean,
            "hookPattern": out["hookPattern"],
            "source": "lesson",
        }

    # ------------------------------------------------------------------
    # 交接包导入导出
    # ------------------------------------------------------------------
    def import_transfer_packet(self, packet: Dict[str, Any]) -> Dict[str, Any]:
        spec_no = self.store.ensure_unique_spec_no(packet["specNo"])
        created = self.store.create_spec(
            {
                "specNo": spec_no,
                "projectId": None,
                "title": packet["title"],
                "scenario": packet["scenario"],
                "rawInput": packet["rawInput"],
                "matchedGlossary": [],
                "clarifyQuestions": [],
                "status": "confirmed",
            }
        )
        return self.store.update_spec(
            created["id"],
            {
                "bizChecklistMd": packet["bizChecklistMd"],
                "deltaSpec": packet["deltaSpec"],
                "bizPromptMd": packet["bizPromptMd"],
                "status": "confirmed",
            },
        )

    def import_transfer(self, fmt: str, payload: str) -> Dict[str, Any]:
        clean = (payload or "").strip()
        if not clean:
            raise ValueError("导入内容为空")
        if fmt == "token":
            return self.import_transfer_packet(decode_transfer_token(clean))
        content = clean
        if not clean.startswith("{"):
            if not os.path.exists(clean):
                raise ValueError(f"交接文件不存在：{clean}")
            with open(clean, "r", encoding="utf-8", newline="") as f:
                content = f.read()
        return self.import_transfer_packet(parse_transfer_file(content))

    def _exportable_spec(self, spec_id: int) -> Dict[str, Any]:
        spec = self.store.get_spec(spec_id)
        if not spec:
            raise ValueError("业务规范单不存在")
        if spec["status"] == "draft":
            raise ValueError("该业务规范单尚未编译完成，无法导出交接包")
        return spec

    def export_token(self, spec_id: int) -> str:
        spec = self._exportable_spec(spec_id)
        return encode_transfer_token(spec)

    def export_transfer_file(self, spec_id: int) -> Tuple[str, str]:
        """返回 (默认文件名, .cfspec.json 文本内容)。"""
        spec = self._exportable_spec(spec_id)
        packet = build_transfer_packet(spec)
        return f"{spec['specNo']}.cfspec.json", serialize_packet(packet)

    # ------------------------------------------------------------------
    # 任务单写入仓库
    # ------------------------------------------------------------------
    def write_task_file(self, spec_id: int, project_id: int) -> str:
        spec = self.store.get_spec(spec_id)
        if not spec:
            raise ValueError("业务规范单不存在")
        if not (spec.get("devPromptMd") or "").strip():
            raise ValueError("请先装配研发执行提示词后再写入仓库")
        project = self.store.get_project(project_id)
        if not project:
            raise ValueError("目标项目不存在")
        if not os.path.exists(project["rootPath"]):
            raise ValueError(f"目标仓库目录不存在：{project['rootPath']}")
        target_dir = Path(project["rootPath"]) / ".contextforge" / "tasks"
        target_dir.mkdir(parents=True, exist_ok=True)
        file_path = target_dir / f"{spec['specNo']}.md"
        file_path.write_text(spec["devPromptMd"], encoding="utf-8", newline="")
        return str(file_path)
