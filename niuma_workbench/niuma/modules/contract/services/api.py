"""合同接口：Token、POST、成功判定与失败详情（从旧客户端抽取）。"""

from __future__ import annotations

import hashlib
import time
from typing import Any, Dict, Tuple

import requests


def fetch_token(settings: Dict[str, Any]) -> str:
    timestamp = int(time.time() * 1000)
    raw = (
        f"{settings['public_key']}{settings['private_key']}"
        f"{timestamp}{settings['private_key']}"
    )
    sign = hashlib.md5(raw.encode("utf-8")).hexdigest()
    payload = {
        "sign": sign,
        "publicKey": settings["public_key"],
        "timestamp": timestamp,
    }
    resp = requests.post(
        settings["base_url"] + "/api/interfaces/auth/token",
        json=payload,
        timeout=settings["timeout"],
    )
    resp.raise_for_status()
    data = resp.json()
    token = (data.get("data") or {}).get("token") or data.get("token")
    if not token:
        raise RuntimeError(f"Token 响应中没有 token：{data}")
    return token


def post_json(
    url: str,
    token: str,
    payload: Dict[str, Any],
    timeout: float,
) -> Tuple[int, str, Any]:
    resp = requests.post(
        url,
        json=payload,
        headers={"Content-Type": "application/json", "token": token},
        timeout=timeout,
    )
    text = resp.text
    try:
        data = resp.json()
    except Exception:
        data = {"raw": text}
    return resp.status_code, text, data


def is_success(data: Any) -> bool:
    """外层接口成功、且内层业务 code 也成功才算成功。"""
    if not isinstance(data, dict):
        return False
    code = data.get("code")
    if code not in (0, 200) and data.get("success") is not True:
        return False
    inner = data.get("data")
    if isinstance(inner, dict) and "code" in inner:
        try:
            return int(inner.get("code")) in (0, 200)
        except (TypeError, ValueError):
            return False
    return True


def result_detail(data: Any) -> str:
    """提炼返回中的外层/内层 code 与 message，便于日志定位失败原因。"""
    if not isinstance(data, dict):
        return str(data)
    if "raw" in data:
        return str(data["raw"])[:1000]
    parts = []
    if "code" in data:
        parts.append(f"外层code={data.get('code')}")
    outer_msg = data.get("message") or data.get("msg")
    if outer_msg:
        parts.append(str(outer_msg))
    inner = data.get("data")
    if isinstance(inner, dict):
        if "code" in inner:
            parts.append(f"内层code={inner.get('code')}")
        inner_msg = inner.get("msg") or inner.get("message")
        if inner_msg:
            parts.append(str(inner_msg))
    return "，".join(parts) if parts else "无返回内容"
