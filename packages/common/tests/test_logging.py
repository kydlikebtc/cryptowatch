"""common.logging：JSON 结构化日志。"""

import io
import json
import logging
from collections.abc import Iterator
from typing import Any

import pytest

from common.logging import configure, get_logger


@pytest.fixture(autouse=True)
def _restore_root_logger() -> Iterator[None]:
    root = logging.getLogger()
    handlers, level = list(root.handlers), root.level
    yield
    root.handlers[:] = handlers
    root.setLevel(level)


def _lines(stream: io.StringIO) -> list[dict[str, Any]]:
    return [json.loads(line) for line in stream.getvalue().splitlines()]


def test_emits_one_json_object_per_line_with_context() -> None:
    stream = io.StringIO()
    configure("squeeze", stream=stream)
    get_logger("squeeze.engine").info("scan_finished", universe=542, 交易所="binance")

    (record,) = _lines(stream)
    assert record["service"] == "squeeze"
    assert record["logger"] == "squeeze.engine"
    assert record["level"] == "info"
    assert record["event"] == "scan_finished"
    assert record["universe"] == 542
    assert record["交易所"] == "binance"
    assert record["ts"].endswith("Z")
    assert "交易所" in stream.getvalue()


def test_level_filtering_and_all_levels() -> None:
    stream = io.StringIO()
    configure("relay", level="WARNING", stream=stream)
    log = get_logger("relay.auth")
    log.debug("d")
    log.info("i")
    log.warning("w", attempt=1)
    log.error("e", attempt=2)

    assert [(r["level"], r["event"]) for r in _lines(stream)] == [("warning", "w"), ("error", "e")]


def test_a_blank_level_is_the_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOG_LEVEL", " ")
    stream = io.StringIO()
    configure("svc", stream=stream)
    get_logger("t").debug("hidden")
    get_logger("t").info("shown")
    assert [line["event"] for line in _lines(stream)] == ["shown"]


def test_level_falls_back_to_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOG_LEVEL", "debug")
    stream = io.StringIO()
    configure("relay", stream=stream)
    get_logger("x").debug("visible")
    assert _lines(stream)[0]["level"] == "debug"


def test_invalid_level_raises() -> None:
    with pytest.raises(ValueError, match="日志级别"):
        configure("relay", level="LOUD")


def test_bind_returns_new_logger_and_merges_context() -> None:
    stream = io.StringIO()
    configure("squeeze", stream=stream)
    base = get_logger("squeeze.collector")
    bound = base.bind(exchange="okx", attempt=1)
    bound.info("retry", attempt=2)
    base.info("plain")

    first, second = _lines(stream)
    assert first["exchange"] == "okx"
    assert first["attempt"] == 2
    assert "exchange" not in second


def test_exception_includes_traceback() -> None:
    stream = io.StringIO()
    configure("squeeze", stream=stream)
    log = get_logger("squeeze.publisher")
    try:
        raise RuntimeError("中继不可达")
    except RuntimeError:
        log.exception("publish_failed", block="squeeze")

    (record,) = _lines(stream)
    assert record["level"] == "error"
    assert record["block"] == "squeeze"
    assert "RuntimeError: 中继不可达" in record["exc"]


def test_reserved_keys_are_prefixed_not_overwritten() -> None:
    stream = io.StringIO()
    configure("squeeze", stream=stream)
    get_logger("a").info("evt", level="S", service="x", ts=1)

    (record,) = _lines(stream)
    assert record["level"] == "info"
    assert record["service"] == "squeeze"
    assert record["ctx_level"] == "S"
    assert record["ctx_service"] == "x"
    assert record["ctx_ts"] == 1


def test_non_serializable_values_fall_back_to_str() -> None:
    stream = io.StringIO()
    configure("squeeze", stream=stream)
    get_logger("a").info("evt", ids=frozenset({"x"}), err=ValueError("boom"))

    (record,) = _lines(stream)
    assert record["ids"] == "frozenset({'x'})"
    assert record["err"] == "boom"


def test_configure_is_idempotent() -> None:
    stream = io.StringIO()
    configure("squeeze", stream=io.StringIO())
    configure("squeeze", stream=stream)
    get_logger("a").info("once")
    assert len(_lines(stream)) == 1


def test_stdlib_loggers_are_formatted_as_json_too() -> None:
    stream = io.StringIO()
    configure("relay", stream=stream)
    logging.getLogger("uvicorn.error").warning("第三方 %s", "消息")

    (record,) = _lines(stream)
    assert record["event"] == "第三方 消息"
    assert record["logger"] == "uvicorn.error"
