"""common.signing：HMAC-SHA256 签名与校验。"""

import hashlib
import hmac

import pytest

from common.signing import sha256_hex, sign, verify

SECRET = "unit-test-secret"
BODY = '{"block":"squeeze","payload":{"币":"测试"}}'.encode()
TS = 1_797_674_400


def _expected(secret: str, ts_s: int, block: str, body: bytes) -> str:
    message = f"{ts_s}.{block}.{hashlib.sha256(body).hexdigest()}".encode()
    return hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()


def test_sha256_hex_matches_hashlib() -> None:
    assert sha256_hex(BODY) == hashlib.sha256(BODY).hexdigest()


def test_sign_matches_spec_message_format() -> None:
    assert sign(SECRET, TS, "squeeze", BODY) == _expected(SECRET, TS, "squeeze", BODY)


def test_sign_is_lowercase_hex_of_sha256_length() -> None:
    signature = sign(SECRET, TS, "core", b"")
    assert len(signature) == 64
    assert signature == signature.lower()
    int(signature, 16)


def test_verify_accepts_valid_signature_inside_window() -> None:
    signature = sign(SECRET, TS, "squeeze", BODY)
    assert verify(SECRET, TS, "squeeze", BODY, signature, now_s=TS + 60, window_s=60)
    assert verify(SECRET, TS, "squeeze", BODY, signature, now_s=TS - 60, window_s=60)


@pytest.mark.parametrize("now_s", [TS + 61, TS - 61])
def test_verify_rejects_timestamp_outside_window(now_s: int) -> None:
    signature = sign(SECRET, TS, "squeeze", BODY)
    assert not verify(SECRET, TS, "squeeze", BODY, signature, now_s=now_s, window_s=60)


def test_verify_rejects_tampered_body_block_ts_and_secret() -> None:
    signature = sign(SECRET, TS, "squeeze", BODY)
    assert not verify(SECRET, TS, "squeeze", BODY + b" ", signature, now_s=TS, window_s=60)
    assert not verify(SECRET, TS, "core", BODY, signature, now_s=TS, window_s=60)
    assert not verify(SECRET, TS + 1, "squeeze", BODY, signature, now_s=TS, window_s=60)
    assert not verify("other-secret", TS, "squeeze", BODY, signature, now_s=TS, window_s=60)


@pytest.mark.parametrize("signature", ["", "zz", "不是十六进制", "a" * 63])
def test_verify_rejects_malformed_signature_without_raising(signature: str) -> None:
    assert not verify(SECRET, TS, "squeeze", BODY, signature, now_s=TS, window_s=60)


def test_verify_accepts_uppercase_hex_signature() -> None:
    signature = sign(SECRET, TS, "squeeze", BODY).upper()
    assert verify(SECRET, TS, "squeeze", BODY, signature, now_s=TS, window_s=60)


def test_verify_uses_constant_time_compare(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[bytes, bytes]] = []
    real = hmac.compare_digest

    def spy(a: bytes, b: bytes) -> bool:
        calls.append((a, b))
        return real(a, b)

    monkeypatch.setattr("common.signing.hmac.compare_digest", spy)
    signature = sign(SECRET, TS, "squeeze", BODY)
    assert verify(SECRET, TS, "squeeze", BODY, signature, now_s=TS, window_s=60)
    assert len(calls) == 1


def test_empty_secret_is_rejected() -> None:
    with pytest.raises(ValueError, match="secret"):
        sign("", TS, "squeeze", BODY)
    with pytest.raises(ValueError, match="secret"):
        verify("", TS, "squeeze", BODY, "00", now_s=TS, window_s=60)


def test_negative_window_is_rejected() -> None:
    with pytest.raises(ValueError, match="window_s"):
        verify(SECRET, TS, "squeeze", BODY, "00", now_s=TS, window_s=-1)
