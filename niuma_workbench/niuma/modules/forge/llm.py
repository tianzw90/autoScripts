"""OpenAI 兼容模型网关：请求、SSE 流式读取、JSON 清洗 + 校验 + 自动重试 1 次。"""

from __future__ import annotations

import codecs
import json
import re
import time
from typing import Any, Callable, Dict, List, Optional

import requests

from niuma.modules.forge.schemas import SchemaError

Message = Dict[str, str]
Parser = Callable[[Any], Any]


def resolve_endpoint(base_url: str) -> str:
    base = (base_url or "").strip().rstrip("/")
    return base if base.endswith("/chat/completions") else f"{base}/chat/completions"


def extract_json_text(raw: str) -> str:
    """清洗 Markdown 代码块围栏，并尽量截取合法 JSON 片段。"""
    text = (raw or "").strip()
    fenced = re.search(r"```(?:json|JSON)?\s*([\s\S]*?)```", text)
    if fenced and fenced.group(1):
        text = fenced.group(1).strip()
    try:
        json.loads(text)
        return text
    except ValueError:
        pass
    first_brace = text.find("{")
    first_bracket = text.find("[")
    start = -1
    end_char = ""
    if first_brace >= 0 and (first_bracket < 0 or first_brace < first_bracket):
        start = first_brace
        end_char = "}"
    elif first_bracket >= 0:
        start = first_bracket
        end_char = "]"
    if start >= 0:
        end = text.rfind(end_char)
        if end > start:
            return text[start : end + 1]
    return text


def parse_with_schema(raw: str, parser: Parser) -> Any:
    cleaned = extract_json_text(raw)
    try:
        parsed = json.loads(cleaned)
    except ValueError as exc:
        raise ValueError(f"JSON 解析失败（{exc}），原始输出片段：{(raw or '')[:160]}")
    try:
        return parser(parsed)
    except SchemaError as exc:
        raise ValueError(f"JSON Schema 校验失败：{exc}")


class LlmGateway:
    """OpenAI 兼容网关；模型配置解析依赖 ForgeStore.。"""

    def __init__(self, store: Any = None) -> None:
        self.store = store

    # ------------------------------------------------------------------
    # 配置解析
    # ------------------------------------------------------------------
    def _pick_profile(
        self, profile: Optional[Dict[str, Any]], role: Optional[str]
    ) -> Dict[str, Any]:
        if profile is not None:
            if not (profile.get("baseUrl") or "").strip() or not (profile.get("modelName") or "").strip():
                raise ValueError("模型配置缺少 baseUrl 或模型名称")
            return profile
        if self.store is None:
            raise ValueError("尚未配置模型：请先到「设置」页添加 OpenAI 兼容模型配置")
        return self.store.resolve_profile(role or "strong")

    @staticmethod
    def _extract_content(payload: Any) -> str:
        if not isinstance(payload, dict):
            return ""
        choices = payload.get("choices") or []
        if not isinstance(choices, list) or not choices:
            return ""
        first = choices[0] if isinstance(choices[0], dict) else {}
        message = first.get("message") if isinstance(first.get("message"), dict) else {}
        content = message.get("content")
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            parts = []
            for part in content:
                if isinstance(part, dict) and isinstance(part.get("text"), str):
                    parts.append(part["text"])
            return "".join(parts)
        return ""

    # ------------------------------------------------------------------
    # HTTP
    # ------------------------------------------------------------------
    def _request(
        self,
        messages: List[Message],
        profile: Dict[str, Any],
        temperature: float,
        stream: bool,
        max_tokens: Optional[int] = None,
    ) -> requests.Response:
        try:
            timeout_ms = int(profile.get("timeoutMs") or 0)
        except (TypeError, ValueError):
            timeout_ms = 0
        if timeout_ms <= 0:
            timeout_ms = 60000
        headers = {"Content-Type": "application/json"}
        api_key = (profile.get("apiKey") or "").strip()
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        body: Dict[str, Any] = {
            "model": (profile.get("modelName") or "").strip(),
            "messages": messages,
            "temperature": temperature,
            "stream": bool(stream),
        }
        if max_tokens and max_tokens > 0:
            body["max_tokens"] = int(max_tokens)
        try:
            resp = requests.post(
                resolve_endpoint(profile.get("baseUrl") or ""),
                json=body,
                headers=headers,
                timeout=timeout_ms / 1000.0,
                stream=bool(stream),
            )
        except requests.Timeout:
            raise ValueError(f"模型请求超时（{timeout_ms} ms）")
        except requests.RequestException as exc:
            raise ValueError(f"模型请求失败：{exc}")
        if resp.status_code >= 400:
            try:
                text = resp.text[:300]
            except Exception:
                text = ""
            text = text or (resp.reason or "")
            resp.close()
            raise ValueError(f"模型接口返回 HTTP {resp.status_code}：{text}")
        return resp

    @staticmethod
    def _raise_if_error(payload: Any) -> None:
        if isinstance(payload, dict):
            error = payload.get("error")
            if isinstance(error, dict) and error.get("message"):
                raise ValueError(f"模型接口错误：{error['message']}")

    # ------------------------------------------------------------------
    # 补全
    # ------------------------------------------------------------------
    def chat_completion(
        self,
        messages: List[Message],
        *,
        role: str = "strong",
        profile: Optional[Dict[str, Any]] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
    ) -> str:
        prof = self._pick_profile(profile, role)
        if temperature is None:
            raw_temp = prof.get("temperature")
            temperature = float(raw_temp) if raw_temp is not None else 0.2
        resp = self._request(messages, prof, float(temperature), False, max_tokens)
        try:
            try:
                payload = resp.json()
            except ValueError:
                raise ValueError("模型接口返回了无法解析的 JSON")
        finally:
            resp.close()
        self._raise_if_error(payload)
        return self._extract_content(payload)

    def chat_completion_stream(
        self,
        messages: List[Message],
        *,
        role: str = "strong",
        profile: Optional[Dict[str, Any]] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
    ) -> str:
        """流式读取（SSE），拼装出完整文本。"""
        prof = self._pick_profile(profile, role)
        if temperature is None:
            raw_temp = prof.get("temperature")
            temperature = float(raw_temp) if raw_temp is not None else 0.2
        resp = self._request(messages, prof, float(temperature), True, max_tokens)
        try:
            content_type = (resp.headers.get("content-type") or "").lower()
            if "text/event-stream" not in content_type:
                try:
                    payload = resp.json()
                except ValueError:
                    raise ValueError("模型接口返回了无法解析的 JSON")
                self._raise_if_error(payload)
                return self._extract_content(payload)

            decoder = codecs.getincrementaldecoder("utf-8")("replace")
            buffer = ""
            chunks: List[str] = []

            def consume_line(line: str) -> None:
                line = line.strip()
                if not line.startswith("data:"):
                    return
                data = line[5:].strip()
                if not data or data == "[DONE]":
                    return
                try:
                    obj = json.loads(data)
                except ValueError:
                    return
                if not isinstance(obj, dict):
                    return
                choices = obj.get("choices") or []
                if not isinstance(choices, list) or not choices:
                    return
                first = choices[0] if isinstance(choices[0], dict) else {}
                delta = first.get("delta") if isinstance(first.get("delta"), dict) else {}
                content = delta.get("content")
                if content is None:
                    message = first.get("message") if isinstance(first.get("message"), dict) else {}
                    content = message.get("content")
                if isinstance(content, str):
                    chunks.append(content)

            for raw_chunk in resp.iter_content(chunk_size=512, decode_unicode=False):
                if not raw_chunk:
                    continue
                buffer += decoder.decode(raw_chunk, False)
                while "\n" in buffer:
                    line, buffer = buffer.split("\n", 1)
                    consume_line(line)
            buffer += decoder.decode(b"", True)
            for line in buffer.split("\n"):
                consume_line(line)
            return "".join(chunks)
        finally:
            resp.close()

    # ------------------------------------------------------------------
    # JSON 输出
    # ------------------------------------------------------------------
    def chat_json(
        self,
        *,
        system: str,
        user: str,
        parser: Parser,
        role: str = "strong",
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        profile: Optional[Dict[str, Any]] = None,
    ) -> Any:
        messages: List[Message] = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
        opts: Dict[str, Any] = {
            "role": role,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "profile": profile,
        }
        raw = self.chat_completion(messages, **opts)
        try:
            return parse_with_schema(raw, parser)
        except ValueError as first_err:
            retry_messages: List[Message] = [
                *messages,
                {"role": "assistant", "content": raw or "（空输出）"},
                {
                    "role": "user",
                    "content": (
                        f"你上一次的输出未通过校验：{first_err}\n"
                        "请修正后重新输出。只输出严格合法的 JSON，禁止包含 Markdown 代码块、注释或任何解释文字。"
                    ),
                },
            ]
            raw2 = self.chat_completion(retry_messages, **opts)
            try:
                return parse_with_schema(raw2, parser)
            except ValueError as second_err:
                raise ValueError(f"模型输出 JSON 校验失败（已自动重试 1 次）：{second_err}")

    # ------------------------------------------------------------------
    # 连通性测试
    # ------------------------------------------------------------------
    def test_model(self, profile: Dict[str, Any]) -> Dict[str, Any]:
        started = time.perf_counter()
        try:
            try:
                timeout_ms = int(profile.get("timeoutMs") or 20000)
            except (TypeError, ValueError):
                timeout_ms = 20000
            test_profile = dict(profile)
            test_profile["timeoutMs"] = min(timeout_ms, 30000)
            reply = self.chat_completion(
                [{"role": "user", "content": "ping，请只回复 pong"}],
                profile=test_profile,
                temperature=0,
                max_tokens=16,
            )
            latency_ms = int((time.perf_counter() - started) * 1000)
            return {
                "ok": True,
                "latencyMs": latency_ms,
                "message": "连接成功",
                "replySnippet": reply.strip()[:80],
            }
        except Exception as exc:  # noqa: BLE001 - 连通性测试需要把异常转成结果
            latency_ms = int((time.perf_counter() - started) * 1000)
            return {
                "ok": False,
                "latencyMs": latency_ms,
                "message": str(exc) or type(exc).__name__,
            }
