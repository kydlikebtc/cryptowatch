"""期权派生量记录：换回基础单位、用期权链自己的时刻、旧链不重复记、缺口告警。"""

from __future__ import annotations

import pytest

from contract import samples
from market.domain import OptionChain
from market.p4.api import CycleCtx
from market.p4.recorder import OPTION_METRICS, Recorder, option_points
from market.p4.storage import P4Store
from market.storage.repo import MarketRepo

from .helpers import MIN, SYMBOL, T0

CYCLE = 5 * MIN
OPTIONS = samples.build_options_block()
MARKET = samples.build_market_block()


def chain(repo: MarketRepo, ts_ms: int) -> None:
    repo.save_option_chain(OptionChain("deribit", SYMBOL, ts_ms, 97_000.0, ()))


def ctx(now_ms: int, *, with_options: bool = True) -> CycleCtx:
    blocks = {"options": OPTIONS, "market": MARKET} if with_options else {"market": MARKET}
    return CycleCtx(now_ms, blocks)


@pytest.fixture
def recorder(repo: MarketRepo, store: P4Store) -> Recorder:
    return Recorder(repo, store, SYMBOL, gap_ms=2 * CYCLE)


def test_values_are_converted_back_to_base_units() -> None:
    assert OPTIONS.gex_total_m is not None
    assert MARKET.maxpain_pull is not None
    got = option_points(OPTIONS, MARKET, T0)
    assert set(got) == set(OPTION_METRICS)
    assert all((p.ts_ms, p.avail_ms) == (T0, T0) for (p,) in got.values())
    assert got["opt.gex_usd"][0].value == pytest.approx(OPTIONS.gex_total_m * 1e6)
    assert got["opt.maxpain_pull"][0].value == MARKET.maxpain_pull.pull


def test_null_fields_leave_no_point() -> None:
    empty = OPTIONS.model_copy(update={"gex_total_m": None, "gamma_flip": None})
    got = option_points(empty, MARKET.model_copy(update={"maxpain_pull": None}), T0)
    assert set(got) == {"opt.skew_25d_7d", "opt.pc_ratio_oi"}
    assert "opt.maxpain_pull" not in option_points(OPTIONS, None, T0)


def test_two_hours_of_cycles_record_one_point_per_option_cycle(
    repo: MarketRepo, store: P4Store, recorder: Recorder
) -> None:
    skipped = T0 + 60 * MIN
    for minute in range(120):
        now = T0 + minute * MIN + 20_000
        due = minute % 5 == 0 and T0 + minute * MIN != skipped
        if due:
            chain(repo, now - 3_000)
        recorder.run(ctx(now, with_options=due))
    points = store.points("opt.gex_usd", 0, 2**60)
    assert len(points) == 23  # 24 个周期缺一个
    assert skipped + 17_000 not in {p.ts_ms for p in points}
    assert points[0].ts_ms == T0 + 17_000


def test_a_stale_chain_is_not_recorded_twice(
    repo: MarketRepo, store: P4Store, recorder: Recorder
) -> None:
    """采集失败的那一轮会用旧链重算 options 块：时刻没变就不是新数据。"""
    chain(repo, T0)
    assert recorder.run(ctx(T0 + 1000)) == 5
    assert recorder.run(ctx(T0 + CYCLE)) == 0
    # 重启之后也记得住上次记到哪
    assert Recorder(repo, store, SYMBOL, gap_ms=CYCLE).run(ctx(T0 + CYCLE)) == 0
    assert len(store.points("opt.gex_usd", 0, 2**60)) == 1


def test_nothing_to_record_without_a_chain_or_an_options_block(
    repo: MarketRepo, recorder: Recorder
) -> None:
    assert recorder.run(ctx(T0)) == 0
    chain(repo, T0)
    assert recorder.run(ctx(T0, with_options=False)) == 0


def test_a_gap_is_reported_once(
    repo: MarketRepo, recorder: Recorder, caplog: pytest.LogCaptureFixture
) -> None:
    chain(repo, T0)
    recorder.run(ctx(T0))
    for minute in range(1, 16):
        recorder.run(ctx(T0 + minute * MIN, with_options=False))
    assert caplog.text.count("options_record_gap") == 1
