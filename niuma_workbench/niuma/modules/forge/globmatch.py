"""轻量 Glob 匹配工具（支持 ** / * / ?），供 MCP 规则匹配与规则体检共用。"""

from __future__ import annotations

import re
from functools import lru_cache
from typing import Iterable, Pattern

_SPECIAL_CHARS = set("\\^$.|+()[]{}")


@lru_cache(maxsize=512)
def glob_to_regex(glob: str) -> Pattern[str]:
    g = glob.replace("\\", "/")
    if g.startswith("./"):
        g = g[2:]
    g = g.lstrip("/")
    out: list[str] = []
    i = 0
    length = len(g)
    while i < length:
        c = g[i]
        if c == "*":
            if i + 1 < length and g[i + 1] == "*":
                if i + 2 < length and g[i + 2] == "/":
                    out.append("(?:.*/)?")
                    i += 3
                else:
                    out.append(".*")
                    i += 2
            else:
                out.append("[^/]*")
                i += 1
        elif c == "?":
            out.append("[^/]")
            i += 1
        elif c in _SPECIAL_CHARS:
            out.append("\\" + c)
            i += 1
        else:
            out.append(c)
            i += 1
    return re.compile("^" + "".join(out) + "$")


def normalize_path(p: str) -> str:
    p = p.replace("\\", "/")
    if p.startswith("./"):
        p = p[2:]
    return p.lstrip("/")


def match_glob(file_path: str, glob: str) -> bool:
    return glob_to_regex(glob).match(normalize_path(file_path)) is not None


def match_any_glob(file_path: str, globs: Iterable[str]) -> bool:
    normalized = normalize_path(file_path)
    return any(glob_to_regex(g).match(normalized) is not None for g in globs)
