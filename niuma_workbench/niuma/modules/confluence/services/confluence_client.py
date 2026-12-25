# -*- coding: utf-8 -*-
"""Confluence REST API 客户端（Data Center PAT / Cloud API Token）。"""

from __future__ import annotations

import base64
import time
from typing import Any

import requests


class ConfluenceError(RuntimeError):
    def __init__(self, message: str, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


class ConfluenceClient:
    def __init__(
        self,
        base_url: str,
        token: str,
        auth_type: str = "pat",
        email: str = "",
        username: str = "",
        password: str = "",
        timeout: int = 30,
        verify: bool = True,
    ):
        self.base = base_url.rstrip("/")
        self.timeout = timeout
        self.verify = verify
        self.session = requests.Session()
        self.session.headers.update({
            "Accept": "application/json",
            "User-Agent": "confluence-publisher/1.0",
            "Content-Type": "application/json",
        })
        auth_type = (auth_type or "pat").lower()
        if auth_type == "cloud":
            raw = f"{email}:{token}".encode("utf-8")
            value = base64.b64encode(raw).decode("ascii")
            self.session.headers["Authorization"] = f"Basic {value}"
        elif auth_type == "basic":
            raw = f"{username}:{password or token}".encode("utf-8")
            value = base64.b64encode(raw).decode("ascii")
            self.session.headers["Authorization"] = f"Basic {value}"
        else:
            self.session.headers["Authorization"] = f"Bearer {token}"

    # ---------------- HTTP ----------------
    def _request(
        self,
        method: str,
        path: str,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        allow_404: bool = False,
    ) -> requests.Response:
        url = self.base + path
        last_error: Exception | None = None
        for attempt in range(4):
            try:
                response = self.session.request(
                    method, url, params=params, json=json_body,
                    timeout=self.timeout, verify=self.verify,
                )
            except requests.RequestException as exc:
                last_error = exc
                if attempt == 3:
                    break
                time.sleep(min(2 ** attempt, 10))
                continue

            if response.status_code == 429 or 500 <= response.status_code < 600:
                if attempt < 3:
                    retry_after = response.headers.get("Retry-After")
                    try:
                        delay = float(retry_after) if retry_after else 2 ** attempt
                    except ValueError:
                        delay = 2 ** attempt
                    time.sleep(min(delay, 30))
                    continue

            if response.status_code == 404 and allow_404:
                return response
            if response.status_code >= 400:
                raise ConfluenceError(
                    f"HTTP {response.status_code} {method} {path}: "
                    f"{response.text[:400]}",
                    status_code=response.status_code,
                )
            return response

        raise ConfluenceError(f"请求失败：{method} {path}: {last_error}")

    def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        response = self._request("GET", path, params=params)
        try:
            return response.json()
        except ValueError as exc:
            raise ConfluenceError(f"返回不是 JSON：{path}") from exc

    def _get_all(
        self,
        path: str,
        params: dict[str, Any] | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        start = 0
        results: list[dict[str, Any]] = []
        while True:
            query = dict(params or {}, start=start, limit=limit)
            data = self._get(path, query)
            batch = data.get("results", []) if isinstance(data, dict) else []
            results.extend(batch)
            if len(batch) < limit:
                break
            start += len(batch)
            if start > 20000:
                break
        return results

    # ---------------- API ----------------
    def get_current_user(self) -> dict[str, Any]:
        return self._get("/rest/api/user/current")

    def get_spaces(self) -> list[dict[str, Any]]:
        return self._get_all(
            "/rest/api/space",
            {"type": "global", "status": "current", "expand": "homepage"},
        )

    def get_pages(self, space_key: str) -> list[dict[str, Any]]:
        return self._get_all(
            "/rest/api/content",
            {"spaceKey": space_key, "type": "page", "expand": "ancestors"},
        )

    def find_page_by_title(self, space_key: str, title: str) -> dict[str, Any] | None:
        data = self._get(
            "/rest/api/content",
            {
                "spaceKey": space_key,
                "type": "page",
                "title": title,
                "expand": "version",
                "limit": 1,
            },
        )
        results = data.get("results", []) if isinstance(data, dict) else []
        return results[0] if results else None

    def create_page(
        self,
        space_key: str,
        title: str,
        storage_html: str,
        parent_id: str = "",
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "type": "page",
            "title": title,
            "space": {"key": space_key},
            "body": {
                "storage": {
                    "value": storage_html,
                    "representation": "storage",
                }
            },
        }
        if parent_id:
            payload["ancestors"] = [{"id": str(parent_id)}]
        response = self._request(
            "POST", "/rest/api/content", json_body=payload
        )
        return response.json()

    def delete_page(self, page_id: str) -> None:
        self._request(
            "DELETE", f"/rest/api/content/{page_id}", allow_404=True
        )

    def page_url(self, page: dict[str, Any]) -> str:
        links = page.get("_links") or {}
        webui = links.get("webui")
        if webui:
            return self.base + webui
        return f"{self.base}/pages/viewpage.action?pageId={page.get('id')}"
