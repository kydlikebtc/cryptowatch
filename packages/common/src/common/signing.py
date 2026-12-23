"""写入口的 HMAC 签名。

消息 = `f"{ts_s}.{block}.{sha256_hex(body)}"`，算法 HMAC-SHA256，输出小写十六进制。
发布器调用 `sign`，中继调用 `verify`；密钥只从配置传入，本模块不读环境变量、不记录密钥。
"""

from __future__ import annotations

import hashlib
import hmac

from common.logging import get_logger

_log = get_logger(__name__)


def sha256_hex(body: bytes) -> str:
    """请求体的 SHA-256，小写十六进制。"""
    return hashlib.sha256(body).hexdigest()


def _require_secret(secret: str) -> bytes:
    if not secret:
        raise ValueError("secret 不能为空")
    return secret.encode("utf-8")


def sign(secret: str, ts_s: int, block: str, body: bytes) -> str:
    """计算签名。

    Args:
        secret: 共享密钥（UTF-8 编码后作为 HMAC key）。
        ts_s: 请求时间戳，Unix 秒，与请求头 `X-Timestamp` 一致。
        block: 块名，与 URL 路径 `/ingest/blocks/{name}` 一致。
        body: 原始请求体字节。

    Returns:
        64 位小写十六进制签名，放进请求头 `X-Signature`。
    """
    key = _require_secret(secret)
    message = f"{ts_s}.{block}.{sha256_hex(body)}".encode()
    return hmac.new(key, message, hashlib.sha256).hexdigest()


def verify(
    secret: str,
    ts_s: int,
    block: str,
    body: bytes,
    signature: str,
    now_s: int,
    window_s: int,
) -> bool:
    """校验签名与时间窗口。

    时间戳须满足 `|now_s - ts_s| <= window_s`；签名用常数时间比较。
    任何不通过都返回 False 并记一条不含密钥与签名的日志，不抛异常。
    """
    _require_secret(secret)
    if window_s < 0:
        raise ValueError(f"window_s 不能为负数: {window_s}")

    skew_s = now_s - ts_s
    if abs(skew_s) > window_s:
        _log.warning(
            "signature_rejected",
            reason="timestamp_out_of_window",
            block=block,
            skew_s=skew_s,
            window_s=window_s,
        )
        return False

    expected = sign(secret, ts_s, block, body)
    provided = signature.strip().lower()
    matched = hmac.compare_digest(expected.encode("ascii"), provided.encode("utf-8"))
    if not matched:
        _log.warning(
            "signature_rejected",
            reason="signature_mismatch",
            block=block,
            skew_s=skew_s,
            body_bytes=len(body),
        )
    return matched
