"""提示词工坊服务层测试：LLM 网关、MCP Server、全局快捷键解析、旧数据迁移。"""

from __future__ import annotations

import json
import os
import socket
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import requests

from niuma.modules.forge.hotkey import MOD_ALT, MOD_CONTROL, MOD_SHIFT, parse_accelerator
from niuma.modules.forge.llm import (
    LlmGateway,
    extract_json_text,
    parse_with_schema,
    resolve_endpoint,
)
from niuma.modules.forge.mcp_server import LocalMcpServer, build_config_snippets
from niuma.modules.forge.store import ForgeStore, default_db_path


# ----------------------------------------------------------------------
# Mock OpenAI 兼容服务
# ----------------------------------------------------------------------
class _MockLlmHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):  # noqa: A002
        return

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length).decode("utf-8")
        body = json.loads(raw)
        server = self.server
        server.requests.append(
            {"path": self.path, "body": body, "auth": self.headers.get("Authorization")}
        )
        behavior = server.behaviors.pop(0) if server.behaviors else "ok"
        if behavior == "http500":
            data = "server boom".encode("utf-8")
            self.send_response(500)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if behavior == "error_json":
            payload = {"error": {"message": "quota exceeded"}}
            self._send_json(payload)
            return
        if behavior == "reply":
            text = server.replies.pop(0) if server.replies else ""
            self._send_json({"choices": [{"message": {"content": text}}]})
            return
        if body.get("stream") and behavior != "stream_as_json":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.end_headers()
            for chunk in (
                {"choices": [{"delta": {"content": "你好"}}]},
                {"choices": [{"delta": {}}]},
                {"choices": [{"delta": {"content": "世界"}}]},
            ):
                self.wfile.write(f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n".encode("utf-8"))
                self.wfile.flush()
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
            return
        if behavior == "stream_as_json":
            self._send_json({"choices": [{"message": {"content": server.replies.pop(0) if server.replies else "fallback"}}]})
            return
        self._send_json({"choices": [{"message": {"content": server.replies.pop(0) if server.replies else "pong"}}]})

    def _send_json(self, payload):
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class _MockLlmServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), _MockLlmHandler)
        self.requests = []
        self.behaviors = []
        self.replies = []


class TestLlmGateway(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.server = _MockLlmServer()
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}/v1"

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self) -> None:
        self.server.requests.clear()
        self.server.behaviors.clear()
        self.server.replies.clear()
        self.gateway = LlmGateway()
        self.profile = {
            "id": "p1",
            "name": "Mock",
            "baseUrl": self.base,
            "apiKey": "sk-test",
            "modelName": "mock-model",
            "temperature": 0.2,
            "timeoutMs": 10000,
        }

    def test_endpoint_resolution(self) -> None:
        self.assertEqual(resolve_endpoint("http://x/v1/"), "http://x/v1/chat/completions")
        self.assertEqual(resolve_endpoint("http://x/v1/chat/completions"), "http://x/v1/chat/completions")

    def test_chat_completion_plain_and_headers(self) -> None:
        self.server.replies.append("pong")
        reply = self.gateway.chat_completion(
            [{"role": "user", "content": "hi"}], profile=self.profile, temperature=0.5, max_tokens=8
        )
        self.assertEqual(reply, "pong")
        req = self.server.requests[-1]
        self.assertEqual(req["path"], "/v1/chat/completions")
        self.assertEqual(req["auth"], "Bearer sk-test")
        self.assertEqual(req["body"]["model"], "mock-model")
        self.assertEqual(req["body"]["temperature"], 0.5)
        self.assertEqual(req["body"]["max_tokens"], 8)
        self.assertFalse(req["body"]["stream"])

        # 无 apiKey 时不发送 Authorization；内容为分片数组时拼接
        self.profile["apiKey"] = ""
        self.server.behaviors.append("ok")
        self.server.replies.append([{"type": "text", "text": "a"}, {"type": "text", "text": "b"}])
        reply2 = self.gateway.chat_completion([{"role": "user", "content": "hi"}], profile=self.profile)
        self.assertEqual(reply2, "ab")
        self.assertIsNone(self.server.requests[-1]["auth"])

    def test_http_error_and_error_payload(self) -> None:
        self.server.behaviors.append("http500")
        with self.assertRaises(ValueError) as ctx:
            self.gateway.chat_completion([{"role": "user", "content": "hi"}], profile=self.profile)
        self.assertIn("HTTP 500", str(ctx.exception))
        self.server.behaviors.append("error_json")
        with self.assertRaises(ValueError) as ctx:
            self.gateway.chat_completion([{"role": "user", "content": "hi"}], profile=self.profile)
        self.assertIn("quota exceeded", str(ctx.exception))

    def test_chat_completion_stream_sse_and_fallback(self) -> None:
        text = self.gateway.chat_completion_stream([{"role": "user", "content": "hi"}], profile=self.profile)
        self.assertEqual(text, "你好世界")
        self.assertTrue(self.server.requests[-1]["body"]["stream"])
        # 非 SSE 响应回退为普通 JSON
        self.server.behaviors.append("stream_as_json")
        self.server.replies.append("fallback-content")
        text2 = self.gateway.chat_completion_stream([{"role": "user", "content": "hi"}], profile=self.profile)
        self.assertEqual(text2, "fallback-content")

    def test_chat_json_success_retry_and_failure(self) -> None:
        parser = lambda obj: obj  # noqa: E731
        self.server.behaviors.extend(["reply", "reply"])
        self.server.replies.append('```json\n{"ok": true}\n```')
        result = self.gateway.chat_json(system="sys", user="usr", parser=parser, profile=self.profile)
        self.assertEqual(result, {"ok": True})

        # 第一次非法 JSON → 自动重试 1 次成功
        self.server.behaviors.extend(["reply", "reply"])
        self.server.replies.extend(["not json at all", '{"ok": 2}'])
        result2 = self.gateway.chat_json(system="sys", user="usr", parser=parser, profile=self.profile)
        self.assertEqual(result2, {"ok": 2})
        retry_body = self.server.requests[-1]["body"]
        self.assertEqual(retry_body["messages"][-2]["role"], "assistant")
        self.assertEqual(retry_body["messages"][-2]["content"], "not json at all")
        self.assertIn("未通过校验", retry_body["messages"][-1]["content"])

        # 两次都失败 → 抛出带重试说明的错误
        self.server.behaviors.extend(["reply", "reply"])
        self.server.replies.extend(["bad", "still bad"])
        with self.assertRaises(ValueError) as ctx:
            self.gateway.chat_json(system="sys", user="usr", parser=parser, profile=self.profile)
        self.assertIn("已自动重试 1 次", str(ctx.exception))

    def test_account_profile_resolution_and_test_model(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        try:
            store = ForgeStore(Path(tmp.name) / "forge.db")
            store.save_settings({"llm": {"profiles": [self.profile]}})
            gateway = LlmGateway(store)
            self.server.replies.append("pong")
            result = gateway.test_model(self.profile)
            self.assertTrue(result["ok"])
            self.assertEqual(result["message"], "连接成功")
            self.assertEqual(result["replySnippet"], "pong")
            self.assertGreaterEqual(result["latencyMs"], 0)

            self.server.behaviors.append("http500")
            failed = gateway.test_model(self.profile)
            self.assertFalse(failed["ok"])
            self.assertIn("HTTP 500", failed["message"])

            store.close()

            # 未配置模型时报错
            empty_store = ForgeStore(Path(tmp.name) / "empty.db")
            with self.assertRaises(ValueError) as ctx:
                LlmGateway(empty_store).chat_completion([{"role": "user", "content": "hi"}], role="strong")
            self.assertIn("尚未配置模型", str(ctx.exception))
            empty_store.close()
        finally:
            tmp.cleanup()

    def test_extract_json_and_parse_errors(self) -> None:
        with self.assertRaises(ValueError) as ctx:
            parse_with_schema("not-json", lambda obj: obj)
        self.assertIn("JSON 解析失败", str(ctx.exception))
        self.assertEqual(extract_json_text("前缀"), "前缀")


# ----------------------------------------------------------------------
# 本地 MCP Server
# ----------------------------------------------------------------------
def _free_port() -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


class _FakeGateway:
    def __init__(self) -> None:
        self.stream_calls = 0
        self.stream_response = "## 1. 任务目标与业务边界\n研发提示词"

    def chat_completion_stream(self, messages, **kwargs):
        self.stream_calls += 1
        return self.stream_response


class TestMcpServer(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.store = ForgeStore(self.base / "forge.db")
        self.gateway = _FakeGateway()
        self.repo = self.base / "repo"
        self.repo.mkdir()
        self.project = self.store.save_project({"name": "Demo 项目", "rootPath": str(self.repo)})
        self.store.upsert_rule(
            {
                "projectId": self.project["id"],
                "ruleKey": "db-global",
                "title": "全局数据库规则",
                "category": "db",
                "preferredPattern": "使用标准 SQL",
            }
        )
        self.store.upsert_rule(
            {
                "projectId": self.project["id"],
                "ruleKey": "backend-only",
                "title": "后端模块规则",
                "scopeGlobs": ["backend/**/*.java"],
                "preferredPattern": "分层架构",
            }
        )
        self.spec = self.store.create_spec(
            {
                "specNo": "REQ-20261224-001",
                "title": "导出功能",
                "scenario": "feature_mod",
                "rawInput": "列表加导出",
                "status": "confirmed",
            }
        )
        self.store.update_spec(
            self.spec["id"],
            {
                "deltaSpec": {"summary": "导出", "acceptanceCriteria": ["可导出当前筛选结果"]},
                "bizChecklistMd": "| 项 | 结论 |",
                "status": "confirmed",
            },
        )
        self.port = _free_port()
        self.server = LocalMcpServer(self.store, self.gateway)
        self.server.start(self.port)
        self.url = f"http://127.0.0.1:{self.port}/mcp"

    def tearDown(self) -> None:
        self.server.stop()
        self.store.close()
        self.tmp.cleanup()

    def _post(self, payload, url=None):
        return requests.post(url or self.url, json=payload, timeout=5)

    def _call_tool(self, name, arguments=None):
        resp = self._post(
            {
                "jsonrpc": "2.0",
                "id": 9,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments or {}},
            }
        )
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertIn("result", body, body)
        return body["result"]

    def _tool_json(self, result):
        return json.loads(result["content"][0]["text"])

    def test_status_and_config_snippets(self) -> None:
        status = self.server.get_status()
        self.assertTrue(status["running"])
        self.assertEqual(status["port"], self.port)
        self.assertEqual(status["endpoint"], f"http://127.0.0.1:{self.port}/mcp")
        self.assertIsNone(status["error"])
        labels = list(status["configSnippets"].keys())
        self.assertEqual(len(labels), 4)
        self.assertIn("claude mcp add --transport http contextforge", status["configSnippets"][labels[0]])
        self.assertIn(self.url, status["configSnippets"][labels[1]])
        self.assertEqual(build_config_snippets("http://127.0.0.1:1/mcp")["Codex（~/.codex/config.toml）"],
                         '[mcp_servers.contextforge]\nurl = "http://127.0.0.1:1/mcp"')

    def test_initialize_list_and_tools(self) -> None:
        resp = self._post(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "t", "version": "1.0"},
                },
            }
        )
        body = resp.json()
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(body["result"]["protocolVersion"], "2025-06-18")
        self.assertEqual(body["result"]["serverInfo"]["name"], "contextforge")
        self.assertIn("tools", body["result"]["capabilities"])

        # 未知协议版本回退到最新支持版本
        resp2 = self._post(
            {"jsonrpc": "2.0", "id": 2, "method": "initialize", "params": {"protocolVersion": "1999-01-01"}}
        )
        self.assertEqual(resp2.json()["result"]["protocolVersion"], "2025-11-25")

        # 通知无响应体，返回 202
        notif = self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self.assertEqual(notif.status_code, 202)
        self.assertEqual(notif.content, b"")

        tools_resp = self._post({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
        tools = tools_resp.json()["result"]["tools"]
        names = [t["name"] for t in tools]
        self.assertEqual(
            names,
            ["list_projects", "pull_biz_spec", "assemble_dev_prompt", "get_module_rules", "record_coding_lesson"],
        )
        pull = next(t for t in tools if t["name"] == "pull_biz_spec")
        self.assertIn("spec_no", pull["inputSchema"]["properties"])
        self.assertEqual(pull["inputSchema"]["required"], ["spec_no"])

        # 未知工具与未知方法
        unknown_tool = self._post(
            {
                "jsonrpc": "2.0",
                "id": 9,
                "method": "tools/call",
                "params": {"name": "nope", "arguments": {}},
            }
        ).json()
        self.assertEqual(unknown_tool["error"]["code"], -32602)
        self.assertIn("Tool nope not found", unknown_tool["error"]["message"])
        unknown_method = self._post({"jsonrpc": "2.0", "id": 4, "method": "foo/bar"}).json()
        self.assertEqual(unknown_method["error"]["code"], -32601)

    def test_tool_list_projects_pull_spec_and_rules(self) -> None:
        projects = self._tool_json(self._call_tool("list_projects"))
        self.assertEqual(len(projects), 1)
        self.assertEqual(projects[0]["projectCode"], self.project["projectCode"])

        missing = self._call_tool("pull_biz_spec", {"spec_no": "REQ-NOPE"})
        self.assertTrue(missing["isError"])
        self.assertIn("未找到单号", missing["content"][0]["text"])

        spec_payload = self._tool_json(self._call_tool("pull_biz_spec", {"spec_no": "REQ-20261224-001"}))
        self.assertEqual(spec_payload["title"], "导出功能")
        self.assertEqual(spec_payload["acceptanceCriteria"], ["可导出当前筛选结果"])

        rules_payload = self._tool_json(
            self._call_tool(
                "get_module_rules",
                {"project_code": self.project["projectCode"], "file_paths": ["backend/src/A.java"]},
            )
        )
        self.assertEqual(rules_payload["count"], 2)
        self.assertEqual({r["ruleKey"] for r in rules_payload["rules"]}, {"db-global", "backend-only"})

        other_rules = self._tool_json(
            self._call_tool(
                "get_module_rules",
                {"project_code": self.project["projectCode"], "file_paths": ["frontend/src/app.ts"]},
            )
        )
        self.assertEqual(other_rules["count"], 1)
        self.assertEqual(other_rules["rules"][0]["ruleKey"], "db-global")

        bad_rules = self._call_tool("get_module_rules", {"project_code": "nope", "file_paths": []})
        self.assertTrue(bad_rules["isError"])

    def test_tool_record_lesson_and_assemble_cache(self) -> None:
        lesson = self._tool_json(
            self._call_tool(
                "record_coding_lesson",
                {
                    "project_code": self.project["projectCode"],
                    "summary": "达梦 SQL 不要用 GROUP_CONCAT",
                    "bad_example": "GROUP_CONCAT(name)",
                    "good_example": "LISTAGG(name, ',')",
                    "scope_glob": "**/*.xml",
                },
            )
        )
        self.assertEqual(lesson["status"], "draft_pending_review")
        rules = self.store.list_rules(self.project["id"])
        created = next(r for r in rules if r["ruleKey"] == lesson["ruleKey"])
        self.assertFalse(created["enabled"])
        self.assertEqual(created["source"], "lesson")
        self.assertEqual(created["scopeGlobs"], ["**/*.xml"])

        bad_lesson = self._call_tool(
            "record_coding_lesson",
            {"project_code": self.project["projectCode"], "summary": " ", "bad_example": "x", "good_example": " "},
        )
        self.assertTrue(bad_lesson["isError"])

        # 首次装配实时调用模型；再次调用读取缓存
        self.assertEqual(self.gateway.stream_calls, 0)
        first = self._call_tool(
            "assemble_dev_prompt",
            {"spec_no": "REQ-20261224-001", "project_code": self.project["projectCode"]},
        )
        self.assertFalse(first.get("isError", False))
        self.assertEqual(first["content"][0]["text"], self.gateway.stream_response)
        self.assertEqual(self.gateway.stream_calls, 1)
        second = self._call_tool(
            "assemble_dev_prompt",
            {"spec_no": "REQ-20261224-001", "project_code": self.project["projectCode"]},
        )
        self.assertEqual(second["content"][0]["text"], self.gateway.stream_response)
        self.assertEqual(self.gateway.stream_calls, 1)

        unknown_project = self._call_tool(
            "assemble_dev_prompt", {"spec_no": "REQ-20261224-001", "project_code": "nope"}
        )
        self.assertTrue(unknown_project["isError"])

    def test_http_errors_and_restart(self) -> None:
        get_resp = requests.get(self.url, timeout=5)
        self.assertEqual(get_resp.status_code, 405)
        self.assertEqual(get_resp.json()["error"]["code"], -32000)

        not_found = requests.post(f"http://127.0.0.1:{self.port}/other", json={}, timeout=5)
        self.assertEqual(not_found.status_code, 404)

        bad_json = requests.post(
            self.url, data=b"{not json", headers={"Content-Type": "application/json"}, timeout=5
        )
        self.assertEqual(bad_json.status_code, 500)
        self.assertIn("合法的 JSON", bad_json.json()["error"]["message"])

        # 端口被占用时优雅失败
        occupied = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        occupied.bind(("127.0.0.1", 0))
        occupied.listen(1)
        busy_port = occupied.getsockname()[1]
        self.server.start(busy_port)
        status = self.server.get_status()
        self.assertFalse(status["running"])
        self.assertTrue(status["error"])
        occupied.close()

        # 重启后恢复可用
        self.server.start(self.port)
        self.assertTrue(self.server.get_status()["running"])
        ping = self._post({"jsonrpc": "2.0", "id": 1, "method": "ping"})
        self.assertEqual(ping.json()["result"], {})

        self.server.stop()
        self.assertFalse(self.server.get_status()["running"])


class TestHotkeyParsing(unittest.TestCase):
    def test_parse_accelerator(self) -> None:
        mods, vk = parse_accelerator("Alt+Shift+P")
        self.assertEqual(mods, MOD_ALT | MOD_SHIFT)
        self.assertEqual(vk, ord("P"))
        mods, vk = parse_accelerator("Ctrl+F5")
        self.assertEqual(mods, MOD_CONTROL)
        self.assertEqual(vk, 0x74)
        with self.assertRaises(ValueError):
            parse_accelerator("Alt+Shift")
        with self.assertRaises(ValueError):
            parse_accelerator("")
        with self.assertRaises(ValueError):
            parse_accelerator("Alt+A+B")
        with self.assertRaises(ValueError):
            parse_accelerator("Alt+NotAKey")


class TestLegacyMigration(unittest.TestCase):
    def test_default_db_path_copies_legacy_contextforge_db(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        try:
            root = Path(tmp.name)
            appdata = root / "appdata"
            legacy_dir = appdata / "context-forge-desktop"
            legacy_dir.mkdir(parents=True)
            legacy_db = legacy_dir / "context-forge.db"
            legacy_store = ForgeStore(legacy_db)
            legacy_store.save_project({"name": "Legacy", "rootPath": "D:/legacy"})
            legacy_store.close()

            data_dir = root / "niuma_data"
            with mock.patch.dict(os.environ, {"APPDATA": str(appdata)}), mock.patch(
                "niuma.modules.forge.store.app_data_dir", return_value=data_dir
            ):
                target = default_db_path()
                self.assertEqual(target, data_dir / "forge" / "forge.db")
                self.assertTrue(target.exists())
                store = ForgeStore(target)
                projects = store.list_projects()
                self.assertEqual(len(projects), 1)
                self.assertEqual(projects[0]["name"], "Legacy")
                store.close()
        finally:
            tmp.cleanup()


if __name__ == "__main__":
    unittest.main()
