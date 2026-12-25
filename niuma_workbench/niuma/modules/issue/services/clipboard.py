"""剪贴板服务：写入 HTML（CF_HTML）与纯文本，供 Confluence 原生表格粘贴。

Windows 使用旧客户端验证过的 Win32 CF_HTML 实现；其他平台回退到 Qt。
"""

from __future__ import annotations

import ctypes
import sys
import time
from ctypes import wintypes

from PySide6.QtCore import QMimeData
from PySide6.QtWidgets import QApplication


def copy_html_table(html_fragment: str, plain_text: str) -> None:
    if sys.platform == "win32":
        _copy_html_win32(html_fragment, plain_text)
        return
    _copy_html_qt(html_fragment, plain_text)


def _copy_html_qt(html_fragment: str, plain_text: str) -> None:
    clipboard = QApplication.clipboard()
    if clipboard is None:
        raise RuntimeError("剪贴板不可用")
    mime = QMimeData()
    mime.setHtml(html_fragment)
    mime.setText(plain_text)
    clipboard.setMimeData(mime)


def _copy_html_win32(html_fragment: str, plain_text: str, hwnd: int = 0) -> None:
    """把 HTML 片段和纯文本同时写入 Windows 剪贴板（CF_HTML + CF_UNICODETEXT）。"""
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32

    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.OpenClipboard.restype = wintypes.BOOL
    user32.EmptyClipboard.restype = wintypes.BOOL
    user32.CloseClipboard.restype = wintypes.BOOL
    user32.RegisterClipboardFormatW.argtypes = [wintypes.LPCWSTR]
    user32.RegisterClipboardFormatW.restype = wintypes.UINT
    user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    user32.SetClipboardData.restype = wintypes.HANDLE
    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = wintypes.HANDLE
    kernel32.GlobalLock.argtypes = [wintypes.HANDLE]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wintypes.HANDLE]
    kernel32.GlobalFree.argtypes = [wintypes.HANDLE]

    def alloc(data: bytes):
        handle = kernel32.GlobalAlloc(0x0002, len(data))
        if not handle:
            raise MemoryError("GlobalAlloc failed")
        pointer = kernel32.GlobalLock(handle)
        if not pointer:
            kernel32.GlobalFree(handle)
            raise MemoryError("GlobalLock failed")
        ctypes.memmove(pointer, data, len(data))
        kernel32.GlobalUnlock(handle)
        return handle

    def release(handle) -> None:
        try:
            kernel32.GlobalFree(handle)
        except Exception:
            pass

    prefix = (
        '<html><head><meta charset="utf-8"></head>'
        "<body><!--StartFragment-->"
    )
    suffix = "<!--EndFragment--></body></html>"
    header_template = (
        "Version:0.9\r\n"
        "StartHTML:{:010d}\r\n"
        "EndHTML:{:010d}\r\n"
        "StartFragment:{:010d}\r\n"
        "EndFragment:{:010d}\r\n"
    )
    base = len(header_template.format(0, 0, 0, 0).encode("utf-8"))
    start_html = base
    start_fragment = start_html + len(prefix.encode("utf-8"))
    end_fragment = start_fragment + len(html_fragment.encode("utf-8"))
    end_html = end_fragment + len(suffix.encode("utf-8"))
    header = header_template.format(
        start_html, end_html, start_fragment, end_fragment
    )
    cf_html = (header + prefix + html_fragment + suffix).encode("utf-8")

    opened = False
    for _ in range(12):
        if user32.OpenClipboard(hwnd or 0):
            opened = True
            break
        time.sleep(0.05)
    if not opened:
        raise RuntimeError("剪贴板被其他程序占用，请稍后重试")

    try:
        user32.EmptyClipboard()
        html_format = user32.RegisterClipboardFormatW("HTML Format")
        if not html_format:
            raise RuntimeError("注册 HTML 剪贴板格式失败")
        html_handle = alloc(cf_html)
        if not user32.SetClipboardData(html_format, html_handle):
            release(html_handle)
            raise RuntimeError("写入 HTML 剪贴板失败")
        text_handle = alloc(plain_text.encode("utf-16-le") + b"\x00\x00")
        if not user32.SetClipboardData(13, text_handle):
            release(text_handle)
    finally:
        user32.CloseClipboard()
