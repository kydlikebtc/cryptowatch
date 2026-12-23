"""共享发布器：签名可被 common.signing.verify 验证；失败重试且不抛异常。"""

import logging

import httpx
import pytest
import respx

from common.clock import FixedClock
from common.signing import verify
from contract import (
    BlockEnvelope,
    PriceTick,
    SqueezeBlock,
    canonical_json,
    parse_squeeze_envelope,
)
from contract.samples import build_core_envelope, build_price_tick, build_squeeze_envelope
from publish import PRICE_BLOCK, PRICE_PATH, PublishConfig, Publisher

NOW_MS = 1_800_000_000_123
SECRET = "test-ingest-secret"
URL = "http://relay.test/ingest/blocks/squeeze"


@pytest.fixture
def envelope() -> BlockEnvelope[SqueezeBlock]:
    return build_squeeze_envelope()


class _Sleeps:
    def __init__(self) -> None:
        self.delays: list[float] = []

    async def __call__(self, delay: float) -> None:
        self.delays.append(delay)


def _publisher(client: httpx.AsyncClient, sleeps: _Sleeps, **overrides: object) -> Publisher:
    kwargs: dict[str, object] = {
        "base_url": "http://relay.test/",
        "secret": SECRET,
        "retries": 3,
        "backoff_s": 0.5,
        **overrides,
    }
    cfg = PublishConfig(**kwargs)  # type: ignore[arg-type]
    return Publisher(client, cfg, FixedClock(NOW_MS), sleep=sleeps)


async def test_signed_post_verifies_with_common_signing(
    respx_mock: respx.MockRouter, envelope: BlockEnvelope[SqueezeBlock]
) -> None:
    route = respx_mock.post(URL).mock(return_value=httpx.Response(204))
    sleeps = _Sleeps()
    async with httpx.AsyncClient() as client:
        assert await _publisher(client, sleeps).publish(envelope) is True

    assert route.call_count == 1
    assert sleeps.delays == []
    request = route.calls.last.request
    ts_s = int(request.headers["X-Timestamp"])
    assert ts_s == NOW_MS // 1000
    assert request.headers["Content-Type"] == "application/json"
    body = request.content
    assert verify(SECRET, ts_s, "squeeze", body, request.headers["X-Signature"], ts_s + 5, 60)
    assert not verify(SECRET, ts_s, "core", body, request.headers["X-Signature"], ts_s, 60)
    assert not verify("other", ts_s, "squeeze", body, request.headers["X-Signature"], ts_s, 60)
    assert parse_squeeze_envelope(body) == envelope  # 中继侧能原样解析并通过哈希校验


async def test_retries_transport_errors_and_5xx_then_succeeds(
    respx_mock: respx.MockRouter, envelope: BlockEnvelope[SqueezeBlock]
) -> None:
    route = respx_mock.post(URL).mock(
        side_effect=[httpx.ConnectError("refused"), httpx.Response(503), httpx.Response(200)]
    )
    sleeps = _Sleeps()
    async with httpx.AsyncClient() as client:
        assert await _publisher(client, sleeps).publish(envelope) is True
    assert route.call_count == 3
    assert sleeps.delays == [0.5, 1.0]


async def test_gives_up_after_retries_without_raising(
    respx_mock: respx.MockRouter, envelope: BlockEnvelope[SqueezeBlock]
) -> None:
    route = respx_mock.post(URL).mock(side_effect=httpx.ReadTimeout("slow"))
    sleeps = _Sleeps()
    async with httpx.AsyncClient() as client:
        assert await _publisher(client, sleeps).publish(envelope) is False
    assert route.call_count == 4  # 首次 + 重试 3 次
    assert sleeps.delays == [0.5, 1.0, 2.0]


@pytest.mark.parametrize("status", [400, 401, 413, 422])
async def test_client_errors_are_not_retried(
    respx_mock: respx.MockRouter, envelope: BlockEnvelope[SqueezeBlock], status: int
) -> None:
    route = respx_mock.post(URL).mock(return_value=httpx.Response(status, json={"error": "x"}))
    sleeps = _Sleeps()
    async with httpx.AsyncClient() as client:
        assert await _publisher(client, sleeps).publish(envelope) is False
    assert route.call_count == 1


async def test_429_is_retried(
    respx_mock: respx.MockRouter, envelope: BlockEnvelope[SqueezeBlock]
) -> None:
    route = respx_mock.post(URL).mock(side_effect=[httpx.Response(429), httpx.Response(204)])
    async with httpx.AsyncClient() as client:
        assert await _publisher(client, _Sleeps()).publish(envelope) is True
    assert route.call_count == 2


async def test_unexpected_errors_do_not_escape(
    respx_mock: respx.MockRouter, envelope: BlockEnvelope[SqueezeBlock]
) -> None:
    respx_mock.post(URL).mock(side_effect=RuntimeError("bug"))
    async with httpx.AsyncClient() as client:
        assert await _publisher(client, _Sleeps(), retries=0).publish(envelope) is False


async def test_publish_all_reports_overall_result(respx_mock: respx.MockRouter) -> None:
    squeeze_route = respx_mock.post(URL).mock(return_value=httpx.Response(204))
    core_route = respx_mock.post("http://relay.test/ingest/blocks/core").mock(
        return_value=httpx.Response(401)
    )
    async with httpx.AsyncClient() as client:
        publisher = _publisher(client, _Sleeps())
        ok = await publisher.publish_all([build_squeeze_envelope(), build_core_envelope()])
    assert ok is False
    assert (squeeze_route.call_count, core_route.call_count) == (1, 1)


def test_config_validation() -> None:
    with pytest.raises(ValueError, match="secret"):
        PublishConfig(base_url="http://x", secret="", retries=3, backoff_s=1.0)
    with pytest.raises(ValueError, match="retries"):
        PublishConfig(base_url="http://x", secret="s", retries=-1, backoff_s=1.0)
    with pytest.raises(ValueError, match="backoff_s"):
        PublishConfig(base_url="http://x", secret="s", retries=0, backoff_s=-1.0)
    with pytest.raises(ValueError, match="base_url"):
        PublishConfig(base_url="relay:8081", secret="s", retries=0, backoff_s=1.0)


def test_secret_never_appears_in_repr() -> None:
    cfg = PublishConfig(base_url="http://x", secret="hunter2-value", retries=0, backoff_s=1.0)
    assert "hunter2-value" not in repr(cfg)


async def test_rejection_log_carries_relay_error_url_and_timestamp(
    respx_mock: respx.MockRouter,
    envelope: BlockEnvelope[SqueezeBlock],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """R-12：422 是 hash_mismatch 还是 invalid_envelope、401 是不是时钟偏差，日志里要能分清。"""
    respx_mock.post(URL).mock(return_value=httpx.Response(422, json={"error": "hash_mismatch"}))
    caplog.set_level(logging.WARNING)
    async with httpx.AsyncClient() as client:
        assert await _publisher(client, _Sleeps()).publish(envelope) is False
    (failed,) = [r for r in caplog.records if r.getMessage() == "publish_attempt_failed"]
    ctx = failed.ctx  # type: ignore[attr-defined]
    assert ctx["outcome"] == "http_422"
    assert "hash_mismatch" in ctx["detail"]
    assert ctx["url"] == URL
    assert ctx["ts_s"] == NOW_MS // 1000
    (gave_up,) = [r for r in caplog.records if r.getMessage() == "publish_gave_up"]
    assert gave_up.ctx["url"] == URL  # type: ignore[attr-defined]
    assert "hash_mismatch" in gave_up.ctx["detail"]  # type: ignore[attr-defined]
    assert SECRET not in caplog.text


async def test_rejection_detail_is_truncated(
    respx_mock: respx.MockRouter,
    envelope: BlockEnvelope[SqueezeBlock],
    caplog: pytest.LogCaptureFixture,
) -> None:
    respx_mock.post(URL).mock(return_value=httpx.Response(500, text="x" * 5000))
    caplog.set_level(logging.WARNING)
    async with httpx.AsyncClient() as client:
        await _publisher(client, _Sleeps(), retries=0).publish(envelope)
    (failed,) = [r for r in caplog.records if r.getMessage() == "publish_attempt_failed"]
    assert len(failed.ctx["detail"]) == 200  # type: ignore[attr-defined]


async def test_stale_block_conflict_is_not_retried(
    respx_mock: respx.MockRouter, envelope: BlockEnvelope[SqueezeBlock]
) -> None:
    route = respx_mock.post(URL).mock(
        return_value=httpx.Response(409, json={"error": "stale_block"})
    )
    async with httpx.AsyncClient() as client:
        assert await _publisher(client, _Sleeps()).publish(envelope) is False
    assert route.call_count == 1


# ------------------------------------------------------------ 实时价（P1 规格第 4 节）

PRICE_URL = "http://relay.test/ingest/price"


async def test_price_tick_is_signed_with_the_price_block_name(
    respx_mock: respx.MockRouter,
) -> None:
    route = respx_mock.post(PRICE_URL).mock(return_value=httpx.Response(204))
    tick = build_price_tick()
    sleeps = _Sleeps()
    async with httpx.AsyncClient() as client:
        assert await _publisher(client, sleeps).publish_price(tick) is True

    request = route.calls.last.request
    ts_s = int(request.headers["X-Timestamp"])
    body = request.content
    assert ts_s == NOW_MS // 1000
    assert verify(SECRET, ts_s, PRICE_BLOCK, body, request.headers["X-Signature"], ts_s, 60)
    assert not verify(SECRET, ts_s, "market", body, request.headers["X-Signature"], ts_s, 60)
    assert PriceTick.model_validate_json(body) == tick
    assert body == canonical_json(tick).encode("utf-8")
    assert (PRICE_BLOCK, PRICE_PATH) == ("price", "/ingest/price")
    assert sleeps.delays == []


@pytest.mark.parametrize(
    "outcome", [httpx.Response(503), httpx.Response(401), httpx.ConnectError("refused")]
)
async def test_price_push_is_never_retried_and_never_raises(
    respx_mock: respx.MockRouter,
    outcome: httpx.Response | Exception,
    caplog: pytest.LogCaptureFixture,
) -> None:
    route = respx_mock.post(PRICE_URL).mock(side_effect=[outcome])
    sleeps = _Sleeps()
    caplog.set_level(logging.WARNING)
    async with httpx.AsyncClient() as client:
        assert await _publisher(client, sleeps).publish_price(build_price_tick()) is False
    assert route.call_count == 1
    assert sleeps.delays == []
    (failed,) = [r for r in caplog.records if r.getMessage() == "publish_price_failed"]
    assert failed.ctx["url"] == PRICE_URL  # type: ignore[attr-defined]
    assert failed.ctx["symbol"] == "BTC"  # type: ignore[attr-defined]
    assert SECRET not in caplog.text


async def test_price_push_swallows_unexpected_errors(respx_mock: respx.MockRouter) -> None:
    respx_mock.post(PRICE_URL).mock(side_effect=RuntimeError("bug"))
    async with httpx.AsyncClient() as client:
        assert await _publisher(client, _Sleeps()).publish_price(build_price_tick()) is False
