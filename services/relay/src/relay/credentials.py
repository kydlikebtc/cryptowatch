"""订阅码与会话令牌：生成、规范化、哈希。明文只在生成那一刻存在，库里只有哈希。"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from typing import Final

from relay.config import CODE_PREFIX_PATTERN

# 32 个字符（每字符 5 比特）：去掉了易混的 0/O 与 1/I。
CODE_ALPHABET: Final = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
CODE_GROUPS: Final = 2
CODE_GROUP_LEN: Final = 4
SESSION_TOKEN_BYTES: Final = 32


def generate_code(prefix: str) -> str:
    """生成一个 `<PREFIX>-XXXX-XXXX` 订阅码（密码学随机，约 40 比特熵）。

    Raises:
        ValueError: 前缀不是 1-12 位字母数字。
    """
    upper = prefix.strip().upper()
    if not CODE_PREFIX_PATTERN.fullmatch(upper):
        raise ValueError(f"订阅码前缀只能是 1-12 位字母或数字: {prefix!r}")
    groups = (
        "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_GROUP_LEN))
        for _ in range(CODE_GROUPS)
    )
    return "-".join((upper, *groups))


def normalize_code(raw: str) -> str:
    """规范化：去掉所有空白（含全角空格、换行），转大写。"""
    return "".join(raw.split()).upper()


def hash_code(pepper: str, raw_code: str) -> str:
    """`HMAC-SHA256(pepper, 规范化后的码)`，小写十六进制。

    Raises:
        ValueError: pepper 为空。
    """
    if not pepper:
        raise ValueError("pepper 不能为空")
    message = normalize_code(raw_code).encode("utf-8")
    return hmac.new(pepper.encode("utf-8"), message, hashlib.sha256).hexdigest()


def new_session_token() -> str:
    """会话令牌明文（只进 Cookie，不落库）。"""
    return secrets.token_urlsafe(SESSION_TOKEN_BYTES)


def hash_token(token: str) -> str:
    """会话令牌的 SHA-256（令牌本身是 256 比特随机数，不需要加盐）。"""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()
