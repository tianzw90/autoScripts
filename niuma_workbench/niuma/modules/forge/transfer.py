""".cfspec.json 文件导入导出与单行压缩口令（CFSPEC1:<gzip+base64>）编解码。"""

from __future__ import annotations

import base64
import binascii
import gzip
import json
import re
from datetime import datetime, timezone
from typing import Any, Dict

from niuma.modules.forge.schemas import SchemaError, parse_transfer_packet

TOKEN_PREFIX = "CFSPEC1:"


def _iso_now() -> str:
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def build_transfer_packet(spec: Dict[str, Any]) -> Dict[str, Any]:
    delta = spec.get("deltaSpec") or {}
    return {
        "format": "cfspec",
        "version": 1,
        "specNo": spec.get("specNo", ""),
        "title": spec.get("title", ""),
        "scenario": spec.get("scenario", "feature_mod"),
        "exportedAt": _iso_now(),
        "rawInput": spec.get("rawInput", ""),
        "bizChecklistMd": spec.get("bizChecklistMd", ""),
        "deltaSpec": delta,
        "bizPromptMd": spec.get("bizPromptMd", ""),
        "glossaryMappings": delta.get("glossaryMappings") or [],
    }


def serialize_packet(packet: Dict[str, Any]) -> str:
    return json.dumps(packet, ensure_ascii=False, indent=2) + "\n"


def parse_transfer_file(content: str) -> Dict[str, Any]:
    try:
        raw = json.loads(content)
    except ValueError:
        raise ValueError("交接文件不是合法的 JSON")
    try:
        return parse_transfer_packet(raw)
    except SchemaError as exc:
        raise ValueError(f"交接文件校验失败：{exc}")


def encode_transfer_token(spec: Dict[str, Any]) -> str:
    packet = build_transfer_packet(spec)
    raw_json = json.dumps(packet, ensure_ascii=False, separators=(",", ":"))
    compressed = gzip.compress(raw_json.encode("utf-8"))
    return TOKEN_PREFIX + base64.b64encode(compressed).decode("ascii")


def decode_transfer_token(token: str) -> Dict[str, Any]:
    cleaned = re.sub(r"\s+", "", (token or "").strip())
    if not cleaned.startswith(TOKEN_PREFIX):
        raise ValueError("口令格式错误：应以 CFSPEC1: 开头")
    b64 = cleaned[len(TOKEN_PREFIX):]
    if not b64:
        raise ValueError("口令内容为空")
    try:
        compressed = base64.b64decode(b64, validate=True)
        raw_bytes = gzip.decompress(compressed)
        text = raw_bytes.decode("utf-8")
    except (binascii.Error, OSError, EOFError, ValueError):
        # 容错：尝试按未压缩的 base64 JSON 解析
        try:
            text = base64.b64decode(b64, validate=True).decode("utf-8")
        except (binascii.Error, ValueError, UnicodeDecodeError):
            raise ValueError("口令解码失败：无法解压或解码内容")
    return parse_transfer_file(text)
