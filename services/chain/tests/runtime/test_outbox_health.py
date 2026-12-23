"""发布与健康汇总。"""

from __future__ import annotations

import pytest

from chain.domain import SourceHealth
from chain.runtime.health import HealthBoard
from chain.runtime.outbox import SRC_RELAY, Outbox
from chain.testing import FakeMarketReader
from common.logging import configure
from contract.samples.cex_sample import build_cex_positions_block
from contract.samples.hl_sample import build_hl_positions_block

from .harness import FakePublisher, clock_at, make_sources

HL = build_hl_positions_block()
CEX = build_cex_positions_block()


async def send(outbox: Outbox, blocks: dict[str, object], now_ms: int = 1_000) -> bool:
    return await outbox.send(blocks, generated_ms=now_ms, cadence_s=60, timeout_s=0.05)  # type: ignore[arg-type]


async def test_unsent_blocks_are_retried_until_replaced() -> None:
    publisher = FakePublisher(fail={"cex_positions"})
    outbox = Outbox(publisher, clock_at())
    assert not await send(outbox, {"cex_positions": CEX}, 1_000)
    (entry,) = outbox.health()
    assert entry.source == SRC_RELAY
    assert not entry.ok
    assert "cex_positions" in str(entry.error)

    publisher.fail.clear()
    assert await send(outbox, {"hl_positions": HL}, 2_000)
    assert publisher.last("cex_positions").generated_ms == 1_000
    assert outbox.health() == ()
    assert await send(outbox, {}, 3_000)
    assert publisher.tried.count("cex_positions") == 2


async def test_newer_block_replaces_the_unsent_one() -> None:
    publisher = FakePublisher(fail={"cex_positions"})
    outbox = Outbox(publisher, clock_at())
    await send(outbox, {"cex_positions": CEX}, 1_000)
    publisher.fail.clear()
    await send(outbox, {"cex_positions": CEX}, 2_000)
    assert [e.generated_ms for e in publisher.sent] == [2_000]


async def test_deadline_only_drops_the_slow_block() -> None:
    publisher = FakePublisher(hang={"cex_positions"})
    outbox = Outbox(publisher, clock_at())
    assert not await send(outbox, {"cex_positions": CEX, "hl_positions": HL})
    assert publisher.blocks() == ["hl_positions"]


async def test_old_failures_do_not_count_against_the_new_batch() -> None:
    publisher = FakePublisher(fail={"cex_positions"})
    outbox = Outbox(publisher, clock_at())
    await send(outbox, {"cex_positions": CEX})
    assert await send(outbox, {"hl_positions": HL})


async def test_health_view_merges_every_source() -> None:
    clock = clock_at()
    sources = make_sources(clock)
    assert sources.hl is not None
    sources.hl.leaderboard.base.ok = False  # type: ignore[attr-defined]
    board = HealthBoard(
        sources, market_configured=True, cex_errors=lambda: {"okx": "oi: 超时"},
        extra=lambda: (SourceHealth("notify.telegram", ok=False, error="不通"),),
    )  # fmt: skip
    view = await board.collect()
    by_name = {entry.source: entry for entry in view.entries}
    assert len(view.entries) == 3 + 3 + 3 + 1 + 1
    assert by_name["okx.v5"].error == "oi: 超时"
    assert by_name["bybit.v5"].ok
    assert view.market_ok is True
    assert view.leaderboard_last_ok_ms is None
    assert view.collected_ms == clock.now_ms()


async def test_unconfigured_market_db_is_shown_but_not_counted() -> None:
    clock = clock_at()
    sources = make_sources(clock, hl=False, market=FakeMarketReader(clock, available=False))
    view = await HealthBoard(sources, market_configured=False, cex_errors=dict).collect()
    assert view.market_ok is None
    assert not view.entries[-1].ok
    assert view.leaderboard_last_ok_ms is None


async def test_credentials_never_leave_through_health_errors(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """数据源的错误文本要进对外发布的块：里面的 URL 不许带用户名密码。"""
    configure("chain")
    leaky = "连接失败: http://SECRET-TOKEN@127.0.0.1:9 不可用（wss://user:pa@ss@host/ws）"
    board = HealthBoard(
        make_sources(clock_at()),
        market_configured=False,
        cex_errors=dict,
        extra=lambda: (SourceHealth("x.ws", False, None, None, leaky),),
    )
    view = await board.collect()
    text = str(view.entries) + capsys.readouterr().err
    assert "source_health_changed" in text
    assert not [word for word in ("SECRET-TOKEN", "user", "pa@ss") if word in text]
    assert "http://***@127.0.0.1:9 不可用" in text
