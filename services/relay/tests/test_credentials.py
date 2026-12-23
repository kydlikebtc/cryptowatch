"""订阅码生成 / 规范化 / 哈希，会话令牌。"""

from __future__ import annotations

import hashlib
import hmac
import re

import pytest

from relay.credentials import (
    CODE_ALPHABET,
    generate_code,
    hash_code,
    hash_token,
    new_session_token,
    normalize_code,
)


def test_alphabet_has_32_unambiguous_chars() -> None:
    assert len(CODE_ALPHABET) == 32
    assert len(set(CODE_ALPHABET)) == 32
    assert not set(CODE_ALPHABET) & set("0O1I")
    assert CODE_ALPHABET.upper() == CODE_ALPHABET


def test_generate_code_format() -> None:
    code = generate_code("DESK")
    assert re.fullmatch(rf"DESK-[{CODE_ALPHABET}]{{4}}-[{CODE_ALPHABET}]{{4}}", code)


def test_generate_code_is_random() -> None:
    assert len({generate_code("X") for _ in range(200)}) == 200


def test_generate_code_uppercases_prefix() -> None:
    assert generate_code("desk").startswith("DESK-")


@pytest.mark.parametrize("prefix", ["", "A B", "A-B", "超长" * 20, "abc!"])
def test_generate_code_rejects_bad_prefix(prefix: str) -> None:
    with pytest.raises(ValueError, match="前缀"):
        generate_code(prefix)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("desk-abcd-efgh", "DESK-ABCD-EFGH"),
        ("  DESK-ABCD-EFGH\n", "DESK-ABCD-EFGH"),
        ("de sk-ab\tcd-ef gh", "DESK-ABCD-EFGH"),
        ("\u3000desk-abcd-efgh\u00a0", "DESK-ABCD-EFGH"),
        ("", ""),
    ],
)
def test_normalize_code(raw: str, expected: str) -> None:
    assert normalize_code(raw) == expected


def test_hash_code_is_hmac_of_normalized() -> None:
    expected = hmac.new(b"pepper", b"DESK-ABCD-EFGH", hashlib.sha256).hexdigest()
    assert hash_code("pepper", " desk-abcd-efgh ") == expected
    assert hash_code("other", "DESK-ABCD-EFGH") != expected


def test_hash_code_requires_pepper() -> None:
    with pytest.raises(ValueError, match="pepper"):
        hash_code("", "DESK-ABCD-EFGH")


def test_session_token_and_hash() -> None:
    token = new_session_token()
    assert len(token) >= 43
    assert token != new_session_token()
    assert hash_token(token) == hashlib.sha256(token.encode()).hexdigest()
