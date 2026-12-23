"""回放：六个块与一串价格、时间平移、--age-s 构造延迟、夹具错误。"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from contract import parse_envelope, samples
from market.runtime.replay import (
    REPLAY_BLOCKS,
    ReplayError,
    ReplayPlan,
    load_fixture_envelopes,
    price_path,
    replay,
    restamp,
)
from market.runtime.testing import ManualClock
from market.runtime.tuning import DAY_MS
from publish import Publisher

from .conftest import Relay

FIXTURES = Path(__file__).resolve().parents[4] / "tests" / "fixtures" / "contract"


async def no_sleep(_seconds: float) -> None:
    return None


def test_replay_blocks_are_the_terminal_blocks() -> None:
    assert samples.TERMINAL_BLOCKS + samples.P2_BLOCKS == REPLAY_BLOCKS  # P1 六个 + P2 三个
    assert [e.block for e in load_fixture_envelopes(FIXTURES)] == list(REPLAY_BLOCKS)


async def test_replay_publishes_six_blocks_then_a_string_of_prices(
    clock: ManualClock, publisher: Publisher, relay: Relay
) -> None:
    sleeps: list[float] = []

    async def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        clock.advance(int(seconds * 1000))

    start_ms = clock.now_ms()
    ok = await replay(FIXTURES, publisher, clock, ReplayPlan(prices=4), sleep=sleep)

    assert ok
    assert relay.names() == list(REPLAY_BLOCKS)
    for body in relay.blocks:
        envelope = parse_envelope(body["block"], body)
        assert envelope.generated_ms == start_ms
    seed = samples.build_price_tick()
    assert [p["price"] for p in relay.prices] == list(price_path(seed.price, 4, 1.0))
    assert [p["ts_ms"] for p in relay.prices] == [start_ms + i * 1000 for i in range(4)]
    assert sleeps == [1.0, 1.0, 1.0]  # 中继每秒最多收一条
    assert len({p["price"] for p in relay.prices}) > 1  # 价格在动


async def test_age_s_backdates_blocks_and_prices(
    clock: ManualClock, publisher: Publisher, relay: Relay
) -> None:
    now_ms = clock.now_ms()
    ok = await replay(FIXTURES, publisher, clock, ReplayPlan(age_s=120, prices=1), sleep=no_sleep)
    assert ok
    assert {b["generated_ms"] for b in relay.blocks} == {now_ms - 120_000}
    assert relay.prices[0]["ts_ms"] == now_ms - 120_000
    health = relay.last("market")["payload"]["data_health"]
    assert all(h["last_ok_ms"] is None or h["last_ok_ms"] <= now_ms - 120_000 for h in health)


async def test_prices_zero_skips_the_price_fixture(
    clock: ManualClock, publisher: Publisher, relay: Relay, tmp_path: Path
) -> None:
    for name in REPLAY_BLOCKS:
        shutil.copy(FIXTURES / f"{name}.envelope.json", tmp_path)
    assert await replay(tmp_path, publisher, clock, ReplayPlan(prices=0), sleep=no_sleep)
    assert relay.prices == []
    assert len(relay.blocks) == len(REPLAY_BLOCKS) == 9
    with pytest.raises(ReplayError, match=r"price\.tick\.json"):
        await replay(tmp_path, publisher, clock, ReplayPlan(prices=1), sleep=no_sleep)
    (tmp_path / "price.tick.json").write_text('{"symbol": "BTC", "price": -1, "ts_ms": 1}')
    with pytest.raises(ReplayError, match="PriceTick"):
        await replay(tmp_path, publisher, clock, ReplayPlan(prices=1), sleep=no_sleep)


async def test_relay_failure_makes_replay_fail(
    clock: ManualClock, publisher: Publisher, relay: Relay
) -> None:
    relay.status = 401
    assert await replay(FIXTURES, publisher, clock, ReplayPlan(prices=2), sleep=no_sleep) is False


def test_missing_or_tampered_fixture_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(ReplayError, match="读不到夹具"):
        load_fixture_envelopes(tmp_path)
    for name in REPLAY_BLOCKS:
        shutil.copy(FIXTURES / f"{name}.envelope.json", tmp_path)
    market = tmp_path / "market.envelope.json"
    body = json.loads(market.read_text())
    body["payload"]["price"] = 1.0  # content_hash 对不上了
    market.write_text(json.dumps(body))
    with pytest.raises(ReplayError, match="不符合契约"):
        load_fixture_envelopes(tmp_path)


def test_restamp_shifts_moments_but_keeps_periods_on_utc_midnight() -> None:
    structure = samples.build_structure_envelope()
    derivatives = samples.build_derivatives_envelope()
    delta = 3 * DAY_MS + 12_345
    now_ms = structure.generated_ms + delta

    moved = restamp(structure, now_ms=now_ms)
    old_pocs, new_pocs = structure.payload.naked_pocs, moved.payload.naked_pocs
    assert [
        n.period_start_ms - o.period_start_ms for o, n in zip(old_pocs, new_pocs, strict=True)
    ] == [3 * DAY_MS] * len(old_pocs)
    assert all(n.period_start_ms % DAY_MS == 0 for n in new_pocs)
    assert moved.content_hash != structure.content_hash
    assert moved.generated_ms == now_ms

    shifted = restamp(derivatives, now_ms=derivatives.generated_ms + delta)
    old_series, new_series = derivatives.payload.basis.series_24h, shifted.payload.basis.series_24h
    assert new_series[-1].ts_ms - old_series[-1].ts_ms == delta

    kept = restamp(derivatives, now_ms=now_ms, keep_times=True)
    assert kept.payload == derivatives.payload
    assert kept.generated_ms == now_ms
