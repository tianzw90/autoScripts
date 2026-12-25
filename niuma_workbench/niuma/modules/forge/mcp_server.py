"""内置本地 MCP Server（无状态 Streamable HTTP，仅监听 127.0.0.1）。

暴露 5 个工具：
- list_projects / pull_biz_spec / assemble_dev_prompt / get_module_rules / record_coding_lesson
"""

from __future__ import annotations

import json
import random
import string
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Optional
from urllib.parse import urlsplit

from niuma.modules.forge.constants import DEFAULT_MCP_PORT
from niuma.modules.forge.engine import BizEngine, _base36
from niuma.modules.forge.globmatch import match_any_glob
from niuma.modules.forge.llm import LlmGateway
from niuma.modules.forge.store import ForgeStore

MAX_BODY_BYTES = 2 * 1024 * 1024
SERVER_INFO = {"name": "contextforge", "version": "1.0.0"}
SERVER_CAPABILITIES = {"tools": {"listChanged": True}}
LATEST_PROTOCOL_VERSION = "2025-11-25"
SUPPORTED_PROTOCOL_VERSIONS = [
    LATEST_PROTOCOL_VERSION,
    "2025-06-18",
    "2025-03-26",
    "2024-11-05",
    "2024-10-07",
]


def build_config_snippets(endpoint: str) -> Dict[str, str]:
    return {
        "Claude Code（命令行添加）": f"claude mcp add --transport http contextforge {endpoint}",
        "Claude Code / 通用 .mcp.json": json.dumps(
            {"mcpServers": {"contextforge": {"type": "http", "url": endpoint}}},
            ensure_ascii=False,
            indent=2,
        ),
        "Cursor（.cursor/mcp.json 或 ~/.cursor/mcp.json）": json.dumps(
            {"mcpServers": {"contextforge": {"url": endpoint}}},
            ensure_ascii=False,
            indent=2,
        ),
        "Codex（~/.codex/config.toml）": f'[mcp_servers.contextforge]\nurl = "{endpoint}"',
    }


TOOL_DEFINITIONS: List[Dict[str, Any]] = [
    {
        "name": "list_projects",
        "title": "列出本地项目",
        "description": "列出已登记的本地代码仓库及 project_code",
        "inputSchema": {
            "type": "object",
            "properties": {},
            "required": [],
            "additionalProperties": False,
        },
    },
    {
        "name": "pull_biz_spec",
        "title": "拉取业务规范",
        "description": "按单号拉取已确认的业务 delta_spec 与验收标准",
        "inputSchema": {
            "type": "object",
            "properties": {
                "spec_no": {"type": "string", "description": "业务规范单号，例如 REQ-20260101-001"}
            },
            "required": ["spec_no"],
            "additionalProperties": False,
        },
    },
    {
        "name": "assemble_dev_prompt",
        "title": "装配研发执行提示词",
        "description": "返回融合了目标仓库规范的完整研发执行提示词（若已生成则直接读取缓存，未生成则实时装配）",
        "inputSchema": {
            "type": "object",
            "properties": {
                "spec_no": {"type": "string", "description": "业务规范单号"},
                "project_code": {"type": "string", "description": "项目编码（可通过 list_projects 获取）"},
            },
            "required": ["spec_no", "project_code"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_module_rules",
        "title": "获取模块规则",
        "description": "根据 AI 即将修改的文件路径列表，匹配 scope_globs 动态返回对应的原子规则与防坑提示",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_code": {"type": "string", "description": "项目编码"},
                "file_paths": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "即将修改的文件路径列表（相对仓库根目录）",
                },
            },
            "required": ["project_code", "file_paths"],
            "additionalProperties": False,
        },
    },
    {
        "name": "record_coding_lesson",
        "title": "记录踩坑规则草稿",
        "description": "允许编码 Agent 在修错后直接将踩坑规则写入本地草稿待研发确认",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_code": {"type": "string", "description": "项目编码"},
                "summary": {"type": "string", "description": "一句话踩坑摘要，将作为规则标题"},
                "bad_example": {"type": "string", "description": "错误写法 / 反例"},
                "good_example": {"type": "string", "description": "正确写法 / 推荐做法"},
                "scope_glob": {
                    "type": "string",
                    "description": "生效路径通配符，默认 **/*",
                },
            },
            "required": ["project_code", "summary", "bad_example", "good_example"],
            "additionalProperties": False,
        },
    },
]


def _ok(data: Any) -> Dict[str, Any]:
    text = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False, indent=2)
    return {"content": [{"type": "text", "text": text}]}


def _fail(message: str) -> Dict[str, Any]:
    return {"content": [{"type": "text", "text": f"错误：{message}"}], "isError": True}


class _McpHttpServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, server_address, node: "LocalMcpServer") -> None:
        self.node = node
        super().__init__(server_address, _McpHandler)


class _McpHandler(BaseHTTPRequestHandler):
    server_version = "ContextForgeMCP/1.0"
    protocol_version = "HTTP/1.1"

    @property
    def node(self) -> "LocalMcpServer":
        return self.server.node  # type: ignore[attr-defined]

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - BaseHTTPRequestHandler 接口
        return

    def _send_bytes(self, status: int, data: bytes, headers: Optional[Dict[str, str]] = None) -> None:
        self.send_response(status)
        if "Content-Type" not in (headers or {}):
            self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if data:
            self.wfile.write(data)

    def _send_json(self, status: int, payload: Any, headers: Optional[Dict[str, str]] = None) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send_bytes(status, data, headers)

    def _method_not_allowed(self) -> None:
        self._send_json(
            405,
            {
                "jsonrpc": "2.0",
                "error": {
                    "code": -32000,
                    "message": "Method not allowed. ContextForge MCP Server 为无状态 Streamable HTTP，请使用 POST /mcp。",
                },
                "id": None,
            },
            {"Allow": "POST"},
        )

    def do_OPTIONS(self) -> None:  # noqa: N802
        self._send_bytes(
            204,
            b"",
            {
                "Access-Control-Allow-Origin": "*",
                "Access-Control-Allow-Methods": "POST, OPTIONS",
                "Access-Control-Allow-Headers": "Content-Type, Accept, Mcp-Session-Id, MCP-Protocol-Version",
            },
        )

    def do_GET(self) -> None:  # noqa: N802
        self._method_not_allowed()

    def do_DELETE(self) -> None:  # noqa: N802
        self._method_not_allowed()

    def do_POST(self) -> None:  # noqa: N802
        try:
            path = urlsplit(self.path).path
            if path not in ("/mcp", "/"):
                self._send_json(404, {"error": "Not Found", "endpoint": "POST /mcp"})
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = 0
            if length > MAX_BODY_BYTES:
                raise ValueError("请求体过大")
            raw = self.rfile.read(length) if length > 0 else b""
            text = raw.decode("utf-8", errors="replace").strip()
            if not text:
                self._send_json(
                    400,
                    {"jsonrpc": "2.0", "error": {"code": -32600, "message": "请求体为空"}, "id": None},
                )
                return
            try:
                body = json.loads(text)
            except ValueError:
                raise ValueError("请求体不是合法的 JSON")
            response = self.node.handle_message(body)
            if response is None:
                self._send_bytes(202, b"")
            else:
                self._send_json(200, response)
        except Exception as exc:  # noqa: BLE001 - 统一转 JSON-RPC 错误
            try:
                self._send_json(
                    500,
                    {"jsonrpc": "2.0", "error": {"code": -32603, "message": str(exc)}, "id": None},
                )
            except Exception:
                pass


class LocalMcpServer:
    """本地 MCP 服务生命周期与 JSON-RPC 分发。"""

    def __init__(self, store: ForgeStore, gateway: Optional[LlmGateway] = None) -> None:
        self.store = store
        self.gateway = gateway or LlmGateway(store)
        self.engine = BizEngine(store, self.gateway)
        self._httpd: Optional[_McpHttpServer] = None
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.RLock()
        self.port = DEFAULT_MCP_PORT
        self.running = False
        self.last_error = ""

    # ------------------------------------------------------------------
    # 生命周期
    # ------------------------------------------------------------------
    def start(self, port: int) -> None:
        self.stop()
        listen_port = (
            int(port)
            if isinstance(port, int) and not isinstance(port, bool) and 1024 <= port <= 65535
            else DEFAULT_MCP_PORT
        )
        self.port = listen_port
        self.last_error = ""
        try:
            httpd = _McpHttpServer(("127.0.0.1", listen_port), self)
        except OSError as exc:
            self.running = False
            self._httpd = None
            self._thread = None
            self.last_error = f"端口 {listen_port} 监听失败：{exc}"
            return
        thread = threading.Thread(
            target=httpd.serve_forever,
            kwargs={"poll_interval": 0.2},
            name="forge-mcp-server",
            daemon=True,
        )
        thread.start()
        with self._lock:
            self._httpd = httpd
            self._thread = thread
            self.running = True

    def stop(self) -> None:
        with self._lock:
            httpd = self._httpd
            thread = self._thread
            self._httpd = None
            self._thread = None
            self.running = False
        if httpd is not None:
            try:
                httpd.shutdown()
            except Exception:
                pass
            try:
                httpd.server_close()
            except Exception:
                pass
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)

    def get_status(self) -> Dict[str, Any]:
        endpoint = f"http://127.0.0.1:{self.port}/mcp"
        return {
            "running": self.running,
            "port": self.port,
            "endpoint": endpoint,
            "error": self.last_error or None,
            "configSnippets": build_config_snippets(endpoint),
        }

    # ------------------------------------------------------------------
    # JSON-RPC 分发
    # ------------------------------------------------------------------
    def handle_message(self, body: Any) -> Any:
        if isinstance(body, list):
            responses: List[Any] = []
            for item in body:
                resp = self._handle_single(item)
                if resp is not None:
                    responses.append(resp)
            return responses if responses else None
        return self._handle_single(body)

    def _handle_single(self, message: Any) -> Optional[Dict[str, Any]]:
        if not isinstance(message, dict):
            return {
                "jsonrpc": "2.0",
                "error": {"code": -32600, "message": "Invalid Request"},
                "id": None,
            }
        is_notification = "id" not in message
        msg_id = message.get("id")
        method = message.get("method")
        params = message.get("params") if isinstance(message.get("params"), dict) else {}

        if method is None:
            # 客户端发来的 response（本服务无状态、不发起请求），忽略
            return None
        if not isinstance(method, str):
            if is_notification:
                return None
            return self._error(msg_id, -32600, "Invalid Request")

        if method == "initialize":
            requested = params.get("protocolVersion")
            protocol_version = (
                requested if requested in SUPPORTED_PROTOCOL_VERSIONS else LATEST_PROTOCOL_VERSION
            )
            result: Any = {
                "protocolVersion": protocol_version,
                "capabilities": SERVER_CAPABILITIES,
                "serverInfo": SERVER_INFO,
            }
            return None if is_notification else self._result(msg_id, result)
        if method == "ping":
            return None if is_notification else self._result(msg_id, {})
        if method == "tools/list":
            return None if is_notification else self._result(msg_id, {"tools": TOOL_DEFINITIONS})
        if method == "tools/call":
            name = params.get("name")
            arguments = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
            if name not in {t["name"] for t in TOOL_DEFINITIONS}:
                return None if is_notification else self._error(msg_id, -32602, f"Tool {name} not found")
            try:
                tool_result = self.call_tool(name, arguments)
            except Exception as exc:  # noqa: BLE001
                tool_result = _fail(str(exc) or type(exc).__name__)
            return None if is_notification else self._result(msg_id, tool_result)
        if method.startswith("notifications/"):
            return None
        return None if is_notification else self._error(msg_id, -32601, f"Method not found: {method}")

    @staticmethod
    def _result(msg_id: Any, result: Any) -> Dict[str, Any]:
        return {"jsonrpc": "2.0", "id": msg_id, "result": result}

    @staticmethod
    def _error(msg_id: Any, code: int, message: str) -> Dict[str, Any]:
        return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}

    # ------------------------------------------------------------------
    # 工具实现
    # ------------------------------------------------------------------
    def call_tool(self, name: str, args: Dict[str, Any]) -> Dict[str, Any]:
        try:
            if name == "list_projects":
                return _ok(
                    [
                        {
                            "projectCode": p["projectCode"],
                            "name": p["name"],
                            "rootPath": p["rootPath"],
                            "techStack": p["techStack"],
                        }
                        for p in self.store.list_projects()
                    ]
                )
            if name == "pull_biz_spec":
                spec_no = str(args.get("spec_no") or "").strip()
                spec = self.store.get_spec_by_no(spec_no)
                if not spec:
                    return _fail(f"未找到单号为 {spec_no} 的业务规范单")
                return _ok(
                    {
                        "specNo": spec["specNo"],
                        "title": spec["title"],
                        "status": spec["status"],
                        "scenario": spec["scenario"],
                        "deltaSpec": spec["deltaSpec"],
                        "acceptanceCriteria": spec["deltaSpec"].get("acceptanceCriteria", []),
                        "bizChecklistMd": spec["bizChecklistMd"],
                    }
                )
            if name == "assemble_dev_prompt":
                spec_no = str(args.get("spec_no") or "").strip()
                project_code = str(args.get("project_code") or "").strip()
                spec = self.store.get_spec_by_no(spec_no)
                if not spec:
                    return _fail(f"未找到单号为 {spec_no} 的业务规范单")
                project = self.store.get_project_by_code(project_code)
                if not project:
                    return _fail(f"未找到项目编码：{project_code}（请先调用 list_projects）")
                if (spec.get("devPromptMd") or "").strip() and spec["status"] != "draft":
                    return _ok(spec["devPromptMd"])
                result = self.engine.assemble_dev_prompt(spec["id"], project["id"])
                return _ok(result["devPromptMd"])
            if name == "get_module_rules":
                project_code = str(args.get("project_code") or "").strip()
                project = self.store.get_project_by_code(project_code)
                if not project:
                    return _fail(f"未找到项目编码：{project_code}（请先调用 list_projects）")
                file_paths = args.get("file_paths")
                if not isinstance(file_paths, list) or not all(isinstance(p, str) for p in file_paths):
                    return _fail("file_paths 必须为字符串数组")
                paths = file_paths if file_paths else [""]
                matched = []
                for r in self.store.list_rules(project["id"]):
                    if r["enabled"] and any(match_any_glob(p, r["scopeGlobs"]) for p in paths):
                        matched.append(
                            {
                                "ruleKey": r["ruleKey"],
                                "title": r["title"],
                                "category": r["category"],
                                "severity": r["severity"],
                                "enforcement": r["enforcement"],
                                "scopeGlobs": r["scopeGlobs"],
                                "antiPattern": r["antiPattern"],
                                "preferredPattern": r["preferredPattern"],
                                "verifyCmd": r["verifyCmd"],
                                "hookPattern": r["hookPattern"],
                            }
                        )
                return _ok(
                    {
                        "projectCode": project["projectCode"],
                        "projectName": project["name"],
                        "filePaths": file_paths,
                        "count": len(matched),
                        "rules": matched,
                    }
                )
            if name == "record_coding_lesson":
                project_code = str(args.get("project_code") or "").strip()
                project = self.store.get_project_by_code(project_code)
                if not project:
                    return _fail(f"未找到项目编码：{project_code}（请先调用 list_projects）")
                summary = str(args.get("summary") or "").strip()
                bad_example = str(args.get("bad_example") or "").strip()
                good_example = str(args.get("good_example") or "").strip()
                scope_glob = args.get("scope_glob")
                if not summary or not good_example:
                    return _fail("summary 与 good_example 不能为空")
                rand = "".join(random.choices(string.ascii_lowercase + string.digits, k=3))
                rule_key = f"lesson-{_base36(int(time.time() * 1000))}{rand}"
                scope = (str(scope_glob).strip() if isinstance(scope_glob, str) else "") or "**/*"
                rule = self.store.upsert_rule(
                    {
                        "projectId": project["id"],
                        "ruleKey": rule_key,
                        "title": summary[:60],
                        "category": "general",
                        "scopeGlobs": [scope],
                        "severity": "must",
                        "enforcement": "prompt",
                        "antiPattern": bad_example,
                        "preferredPattern": good_example,
                        "source": "lesson",
                        "enabled": False,
                        "sortOrder": 100,
                    }
                )
                return _ok(
                    {
                        "id": rule["id"],
                        "ruleKey": rule["ruleKey"],
                        "status": "draft_pending_review",
                        "message": "已写入本地规则草稿（默认未启用），请在 ContextForge「规则工坊」中确认并启用",
                    }
                )
        except Exception as exc:  # noqa: BLE001 - 工具异常转为工具错误结果
            return _fail(str(exc) or type(exc).__name__)
        return _fail(f"未知工具：{name}")
