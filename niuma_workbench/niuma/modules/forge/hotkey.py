"""Windows 全局快捷键：RegisterHotKey + 独立消息循环线程。

支持 Electron Accelerator 风格字符串（如 Alt+Shift+P），
按下时通过 Qt 信号（跨线程自动排队）通知主线程。
"""

from __future__ import annotations

import ctypes
import sys
import threading
from typing import Optional, Tuple

from PySide6.QtCore import QObject, Signal

WM_HOTKEY = 0x0312
WM_QUIT = 0x0012
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000
HOTKEY_ID = 0x4E4D

_MODIFIER_NAMES = {
    "alt": MOD_ALT,
    "option": MOD_ALT,
    "shift": MOD_SHIFT,
    "ctrl": MOD_CONTROL,
    "control": MOD_CONTROL,
    "cmdorctrl": MOD_CONTROL,
    "commandorcontrol": MOD_CONTROL,
    "command": MOD_CONTROL,
    "cmd": MOD_CONTROL,
    "super": MOD_WIN,
    "meta": MOD_WIN,
    "win": MOD_WIN,
    "windows": MOD_WIN,
}

_SPECIAL_KEYS = {
    "space": 0x20,
    "tab": 0x09,
    "enter": 0x0D,
    "return": 0x0D,
    "esc": 0x1B,
    "escape": 0x1B,
    "backspace": 0x08,
    "delete": 0x2E,
    "del": 0x2E,
    "insert": 0x2D,
    "ins": 0x2D,
    "up": 0x26,
    "down": 0x28,
    "left": 0x25,
    "right": 0x27,
    "home": 0x24,
    "end": 0x23,
    "pageup": 0x21,
    "pagedown": 0x22,
    "plus": 0xBB,
    "minus": 0xBD,
}


def _key_to_vk(key: str) -> Optional[int]:
    if len(key) == 1:
        up = key.upper()
        if "A" <= up <= "Z" or "0" <= up <= "9":
            return ord(up)
    up = key.upper()
    if up.startswith("F") and up[1:].isdigit():
        n = int(up[1:])
        if 1 <= n <= 24:
            return 0x70 + n - 1
    low = key.lower()
    if low in _SPECIAL_KEYS:
        return _SPECIAL_KEYS[low]
    if sys.platform == "win32" and len(key) == 1:
        try:
            res = ctypes.windll.user32.VkKeyScanW(ctypes.c_wchar(key))
            if res != -1:
                return res & 0xFF
        except Exception:
            return None
    return None


def parse_accelerator(accelerator: str) -> Tuple[int, int]:
    """解析快捷键字符串为 (modifiers, virtual_key)。"""
    parts = [p.strip() for p in (accelerator or "").split("+") if p.strip()]
    if not parts:
        raise ValueError("快捷键为空")
    modifiers = 0
    key: Optional[str] = None
    for part in parts:
        low = part.lower()
        if low in _MODIFIER_NAMES:
            modifiers |= _MODIFIER_NAMES[low]
        else:
            if key is not None:
                raise ValueError(f"快捷键包含多个主键：{accelerator}")
            key = part
    if key is None:
        raise ValueError(f"快捷键缺少主键：{accelerator}")
    vk = _key_to_vk(key)
    if vk is None:
        raise ValueError(f"不支持的按键：{key}")
    return modifiers, vk


class _HotkeyThread(threading.Thread):
    def __init__(self, modifiers: int, vk: int, callback) -> None:
        super().__init__(name="forge-hotkey", daemon=True)
        self.modifiers = modifiers
        self.vk = vk
        self.callback = callback
        self.ready = threading.Event()
        self.ok = False
        self.error = ""
        self.thread_id = 0

    def run(self) -> None:  # noqa: C901 - Win32 消息循环
        import ctypes.wintypes as wt

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        user32.RegisterHotKey.argtypes = [wt.HWND, ctypes.c_int, wt.UINT, wt.UINT]
        user32.RegisterHotKey.restype = wt.BOOL
        user32.UnregisterHotKey.argtypes = [wt.HWND, ctypes.c_int]
        user32.UnregisterHotKey.restype = wt.BOOL
        user32.GetMessageW.argtypes = [
            ctypes.POINTER(wt.MSG),
            wt.HWND,
            wt.UINT,
            wt.UINT,
        ]
        user32.GetMessageW.restype = ctypes.c_int
        user32.PeekMessageW.argtypes = [
            ctypes.POINTER(wt.MSG),
            wt.HWND,
            wt.UINT,
            wt.UINT,
            wt.UINT,
        ]
        user32.PeekMessageW.restype = wt.BOOL
        kernel32.GetCurrentThreadId.restype = wt.DWORD

        self.thread_id = int(kernel32.GetCurrentThreadId())
        msg = wt.MSG()
        # 确保线程消息队列已创建，后续 PostThreadMessageW(WM_QUIT) 才能生效
        user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)
        if not user32.RegisterHotKey(None, HOTKEY_ID, self.modifiers | MOD_NOREPEAT, self.vk):
            err = ctypes.get_last_error()
            self.error = f"快捷键注册失败：可能被其他程序占用或格式无效（错误码 {err}）"
            self.ready.set()
            return
        self.ok = True
        self.ready.set()
        try:
            while True:
                ret = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if ret == 0 or ret == -1:
                    break
                if msg.message == WM_HOTKEY and msg.wParam == HOTKEY_ID:
                    try:
                        self.callback()
                    except Exception:
                        pass
        finally:
            try:
                user32.UnregisterHotKey(None, HOTKEY_ID)
            except Exception:
                pass

    def stop(self) -> None:
        if self.thread_id and sys.platform == "win32":
            try:
                ctypes.windll.user32.PostThreadMessageW(self.thread_id, WM_QUIT, 0, 0)
            except Exception:
                pass


class GlobalHotkey(QObject):
    """全局快捷键管理器；triggered 信号在主线程触发。"""

    triggered = Signal()

    def __init__(self, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self._thread: Optional[_HotkeyThread] = None
        self._accelerator = ""

    def apply(self, enabled: bool, accelerator: str) -> Tuple[bool, str]:
        """注册 / 更新全局快捷键；返回 (ok, error)。"""
        self.unregister()
        if not enabled or not (accelerator or "").strip():
            return True, ""
        if sys.platform != "win32":
            return False, "全局快捷键仅支持 Windows"
        acc = accelerator.strip()
        try:
            modifiers, vk = parse_accelerator(acc)
        except ValueError as exc:
            return False, str(exc)
        thread = _HotkeyThread(modifiers, vk, lambda: self.triggered.emit())
        thread.start()
        if not thread.ready.wait(timeout=3.0) or not thread.ok:
            return False, thread.error or "快捷键注册失败：可能被其他程序占用或格式无效"
        self._thread = thread
        self._accelerator = acc
        return True, ""

    def unregister(self) -> None:
        thread = self._thread
        self._thread = None
        self._accelerator = ""
        if thread is not None:
            thread.stop()
            thread.join(timeout=1.5)

    @property
    def accelerator(self) -> str:
        return self._accelerator
