"""本地主密钥生成与 Fernet 对称加解密封装。"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

from cryptography.fernet import Fernet, InvalidToken


APP_DIR_NAME = ".db_diff_sync_tool"
KEY_FILE_NAME = "master.key"


def get_app_data_dir() -> Path:
    """获取本地应用数据目录（默认 ~/.db_diff_sync_tool）。"""
    app_dir = Path.home() / APP_DIR_NAME
    app_dir.mkdir(parents=True, exist_ok=True)
    return app_dir


class CryptoUtil:
    """基于 Fernet 的密码加解密工具。"""

    def __init__(self, key_path: Optional[Path] = None) -> None:
        self.key_path = key_path or (get_app_data_dir() / KEY_FILE_NAME)
        self._fernet = Fernet(self._load_or_create_key())

    def _load_or_create_key(self) -> bytes:
        if self.key_path.exists():
            key = self.key_path.read_bytes().strip()
            if key:
                return key

        self.key_path.parent.mkdir(parents=True, exist_ok=True)
        key = Fernet.generate_key()
        self.key_path.write_bytes(key)
        try:
            os.chmod(self.key_path, 0o600)
        except OSError:
            # Windows 环境下忽略 POSIX 权限位设置
            pass
        return key

    def encrypt(self, plaintext: str) -> str:
        """加密明文字符串，返回 UTF-8 密文字符串。"""
        if plaintext is None:
            plaintext = ""
        token = self._fernet.encrypt(plaintext.encode("utf-8"))
        return token.decode("utf-8")

    def decrypt(self, ciphertext: str) -> str:
        """解密密文字符串，返回明文字符串。"""
        if not ciphertext:
            return ""
        try:
            plain = self._fernet.decrypt(ciphertext.encode("utf-8"))
            return plain.decode("utf-8")
        except InvalidToken as exc:
            raise ValueError("密码解密失败：主密钥不匹配或密文已损坏") from exc


_default_crypto: Optional[CryptoUtil] = None


def get_crypto_util() -> CryptoUtil:
    global _default_crypto
    if _default_crypto is None:
        _default_crypto = CryptoUtil()
    return _default_crypto
