"""Qt 富文本 HTML 与知识库 Storage Format 之间的轻量转换。

可视化编辑器使用 QTextEdit；Qt 导出的 HTML 会带大量 style/span。
这里把它清理成 Confluence Storage Format 能接受的干净标签：
标题、段落、列表、表格、链接、粗体/斜体/下划线、pre/code 等。

可视化模式不保留 Confluence 宏（``ac:`` / ``ri:`` 等）等高级标签；
需要这些标签时请使用「高级 HTML」模式。
"""

from __future__ import annotations

import re
from html import escape
from html.parser import HTMLParser
from typing import Dict, List


_ALLOWED_TAGS = {
    "h1", "h2", "h3", "h4", "h5", "h6",
    "p", "div", "br", "hr",
    "strong", "b", "em", "i", "u", "s", "del",
    "ul", "ol", "li",
    "table", "thead", "tbody", "tfoot", "tr", "th", "td",
    "pre", "code", "blockquote", "a",
}
_VOID_TAGS = {"br", "hr"}
_SKIP_TAGS = {"style", "script", "title"}
_IGNORED_TAGS = {"html", "head", "meta", "body", "link", "base"}
_HEADING_TAGS = {"h1", "h2", "h3", "h4", "h5", "h6"}

_WEIGHT_RE = re.compile(r"font-weight\s*:\s*(\d+|bold)", re.I)
_ITALIC_RE = re.compile(r"font-style\s*:\s*italic", re.I)
_UNDERLINE_RE = re.compile(r"text-decoration\s*:[^;]*underline", re.I)
_MONO_RE = re.compile(r"font-family\s*:[^;]*(monospace|consolas|courier)", re.I)


class _StorageSanitizer(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: List[str] = []
        self._skip_depth = 0
        self._span_stack: List[List[str]] = []
        self._table_stack: List[Dict[str, int]] = []
        self._cell_stack: List[str] = []
        self._heading_depth = 0
        self._pre_depth = 0

    # ------------------------------------------------------------------
    # 标签
    # ------------------------------------------------------------------
    def handle_starttag(self, tag: str, attrs) -> None:
        tag = tag.lower()
        if tag in _IGNORED_TAGS:
            return
        if tag in _SKIP_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth:
            return
        if tag == "span":
            self._open_span(attrs)
            return
        if tag == "table":
            self._table_stack.append({"row": 0})
            self.parts.append("<table>")
            return
        if tag == "tr":
            self.parts.append("<tr>")
            return
        if tag in ("td", "th"):
            self._open_cell(tag, attrs)
            return
        if tag in _VOID_TAGS:
            self.parts.append(f"<{tag} />")
            return
        if tag in _ALLOWED_TAGS:
            if tag in _HEADING_TAGS:
                self._heading_depth += 1
            if tag == "pre":
                self._pre_depth += 1
            self.parts.append(self._tag_with_attrs(tag, attrs))
            return
        # 未知标签（例如 Confluence 宏）在可视化模式下丢弃标签、保留内容。

    def handle_startendtag(self, tag: str, attrs) -> None:
        tag = tag.lower()
        if self._skip_depth:
            return
        if tag in _VOID_TAGS:
            self.parts.append(f"<{tag} />")

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in _SKIP_TAGS:
            if self._skip_depth:
                self._skip_depth -= 1
            return
        if self._skip_depth:
            return
        if tag == "span":
            self._close_span()
            return
        if tag in ("td", "th"):
            close_tag = self._cell_stack.pop() if self._cell_stack else "td"
            self.parts.append(f"</{close_tag}>")
            return
        if tag == "tr":
            self.parts.append("</tr>")
            if self._table_stack:
                self._table_stack[-1]["row"] += 1
            return
        if tag == "table":
            self.parts.append("</table>")
            if self._table_stack:
                self._table_stack.pop()
            return
        if tag in _ALLOWED_TAGS:
            if tag in _HEADING_TAGS and self._heading_depth:
                self._heading_depth -= 1
            if tag == "pre" and self._pre_depth:
                self._pre_depth -= 1
            self.parts.append(f"</{tag}>")

    def handle_data(self, data: str) -> None:
        if not self._skip_depth and data:
            self.parts.append(escape(data, quote=False))

    # ------------------------------------------------------------------
    # 内部
    # ------------------------------------------------------------------
    def _open_span(self, attrs) -> None:
        style = dict(attrs).get("style", "") or ""
        wrappers: List[str] = []
        if not self._heading_depth and not self._pre_depth:
            weight = _WEIGHT_RE.search(style)
            if weight:
                value = weight.group(1).lower()
                if value == "bold" or (value.isdigit() and int(value) >= 600):
                    wrappers.append("strong")
            if _ITALIC_RE.search(style):
                wrappers.append("em")
            if _UNDERLINE_RE.search(style):
                wrappers.append("u")
            if not wrappers and _MONO_RE.search(style):
                wrappers.append("code")
        for wrapper in wrappers:
            self.parts.append(f"<{wrapper}>")
        self._span_stack.append(wrappers)

    def _close_span(self) -> None:
        wrappers = self._span_stack.pop() if self._span_stack else []
        for wrapper in reversed(wrappers):
            self.parts.append(f"</{wrapper}>")

    def _open_cell(self, tag: str, attrs) -> None:
        row_index = 0
        if self._table_stack:
            row_index = self._table_stack[-1]["row"]
        # Qt 导出时会把 <th> 变成 td + bold；第一行统一还原成表头。
        emitted = "th" if tag == "th" or row_index == 0 else "td"
        self._cell_stack.append(emitted)
        kept = []
        attr_map = dict(attrs)
        for name in ("colspan", "rowspan"):
            value = attr_map.get(name)
            if value:
                kept.append((name, value))
        self.parts.append(self._tag_with_attrs(emitted, kept))

    @staticmethod
    def _tag_with_attrs(tag: str, attrs) -> str:
        kept = []
        for name, value in attrs:
            name = name.lower()
            if tag == "a" and name == "href" and value:
                kept.append((name, value))
            elif tag in ("td", "th") and name in ("colspan", "rowspan") and value:
                kept.append((name, value))
        if not kept:
            return f"<{tag}>"
        rendered = " ".join(
            f'{name}="{escape(str(value), quote=True)}"' for name, value in kept
        )
        return f"<{tag} {rendered}>"


def editor_html_to_storage(html: str) -> str:
    """把 QTextEdit.toHtml() 的结果清洗成 Confluence Storage Format。"""
    parser = _StorageSanitizer()
    parser.feed(html or "")
    parser.close()
    cleaned = "".join(parser.parts).strip()
    # 去掉 Qt 常见空段落，避免页面出现大量空白。
    cleaned = re.sub(r"(?:<p>\s*</p>\s*){2,}", "<p></p>", cleaned)
    cleaned = re.sub(r"^(?:<p>\s*</p>\s*)+", "", cleaned)
    cleaned = re.sub(r"(?:\s*<p>\s*</p>)+$", "", cleaned)
    # 占位符必须是块级内容，不能包在 <p> 里，否则渲染后会变成 <p><table>。
    cleaned = re.sub(
        r"<p>(?:\s|&nbsp;)*\{\{issue_table\}\}(?:\s|&nbsp;)*</p>",
        "{{issue_table}}",
        cleaned,
    )
    return cleaned.strip()


def storage_to_editor_html(template: str) -> str:
    """给可视化编辑器加载用：给无边框表格补上边框，并高亮 Issue 占位符。"""
    html = template or ""
    html = re.sub(
        r"<table(?![^>]*\bborder=)",
        '<table border="1" cellspacing="0" cellpadding="6"',
        html,
        flags=re.I,
    )
    html = html.replace(
        "{{issue_table}}",
        '<span style="background-color:#FFF3C4;color:#04122E;">'
        "{{issue_table}}</span>",
    )
    return html
