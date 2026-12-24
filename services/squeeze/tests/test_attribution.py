"""归因回填：严禁未来数据。"""

import asyncio
import logging
import random
from collections.abc import Iterator
from pathlib import Path

import pytest

from contract import SqueezeRules
from squeeze.attribution import BackfillConfig, backfill, compute_outcome
from squeeze.domain import Kline
from squeeze.storage import (
    OutcomeValues,
    RunRecord,
    SignalDraft,
    SqueezeRepo,
    create_db_engine,
)
from squeeze.testing import FakeCollector, make_klines
from squeeze.windows import KLINE_15M_MS, expired_windows, is_due, window_bounds

M15 = KLINE_15M_MS
HOUR_MS = 3_600_000
T0 = 1_800_000_000_000 - 1_800_000_000_000 % M15  # 对齐到 15 分钟
CFG = BackfillConfig(give_up_h=48.0, max_signals=100)
ALL_EXPIRED = T0 + (72 + 48) * HOUR_MS + 16 * 60_000
"""T0 触发的信号，四个窗口都刚过放弃期限。"""


def test_window_bounds_aligned_and_unaligned() -> None:
    assert window_bounds(T0, 4) == (T0, T0 + 4 * HOUR_MS)
    # 触发在 K 线中途：第一根「完整」K 线从下一个 15 分钟整点开始；末根须在窗口结束前收盘
    assert window_bounds(T0 + 1, 4) == (T0 + M15, T0 + 4 * HOUR_MS)
    assert window_bounds(T0 + M15 - 1, 4) == (T0 + M15, T0 + 4 * HOUR_MS)


@pytest.mark.parametrize(
    ("elapsed_ms", "due"),
    [
        (4 * HOUR_MS, False),
        (4 * HOUR_MS + 15 * 60_000 - 1, False),
        (4 * HOUR_MS + 15 * 60_000, True),
    ],
)
def test_not_due_until_window_plus_settle_delay(elapsed_ms: int, due: bool) -> None:
    assert is_due(T0, 4, now_ms=T0 + elapsed_ms, settle_delay_min=15) is due


def _calc(klines: tuple[Kline, ...], *, triggered_ms: int = T0, now_ms: int | None = None):  # type: ignore[no-untyped-def]
    return compute_outcome(
        price=100.0,
        triggered_ms=triggered_ms,
        window_h=4,
        klines=klines,
        now_ms=T0 + 5 * HOUR_MS if now_ms is None else now_ms,
        min_coverage_pct=90.0,
    )


def test_ret_mfe_mae_long_view() -> None:
    closes = [101.0, 110.0, 95.0, 90.0] + [104.0] * 12
    calc = _calc(make_klines(T0, closes))
    assert calc.reason is None
    assert calc.values is not None
    assert (calc.values.ret_pct, calc.values.mfe_pct, calc.values.mae_pct) == (4.0, 10.0, -10.0)
    assert (calc.used, calc.expected) == (16, 16)
    assert calc.values.filled_ms == T0 + 5 * HOUR_MS


def test_bars_before_trigger_and_after_window_are_ignored() -> None:
    inside = make_klines(T0, [100.0] * 16)
    before = Kline(open_ms=T0 - M15, open=100.0, high=900.0, low=1.0, close=100.0)
    after = Kline(open_ms=T0 + 4 * HOUR_MS, open=100.0, high=900.0, low=1.0, close=500.0)
    calc = _calc((before, *inside, after))
    assert calc.values is not None
    assert (calc.values.ret_pct, calc.values.mfe_pct, calc.values.mae_pct) == (0.0, 0.0, 0.0)
    assert calc.used == 16


def test_bar_containing_the_trigger_is_not_used() -> None:
    # 触发发生在 T0 那根 K 线中途：该根的高低点含触发前的价格，不能用
    trigger = T0 + 60_000
    partial = Kline(open_ms=T0, open=100.0, high=900.0, low=1.0, close=100.0)
    rest = make_klines(T0 + M15, [100.0] * 15)
    last_partial = Kline(open_ms=T0 + 4 * HOUR_MS, open=100.0, high=900.0, low=1.0, close=7.0)
    calc = _calc((partial, *rest, last_partial), triggered_ms=trigger)
    assert calc.values is not None
    assert (calc.values.mfe_pct, calc.values.mae_pct, calc.values.ret_pct) == (0.0, 0.0, 0.0)
    assert (calc.used, calc.expected) == (15, 15)


def test_unclosed_bars_are_ignored() -> None:
    klines = make_klines(T0, [100.0] * 16)
    # now 落在第 10 根中途：只有前 9 根已收盘 → 覆盖不足，不回填
    calc = _calc(klines, now_ms=T0 + 9 * M15 + 1)
    assert calc.values is None
    assert calc.reason == "kline_gap"
    assert calc.used == 9


@pytest.mark.parametrize(("missing", "filled"), [(0, True), (1, True), (2, False), (16, False)])
def test_gap_threshold(missing: int, filled: bool) -> None:
    klines = make_klines(T0, [100.0] * 16)
    kept = klines[: 8 - missing] + klines[8:] if missing < 16 else ()
    calc = _calc(kept)
    assert (calc.values is not None) is filled
    assert calc.reason == (None if filled else "kline_gap")


def test_missing_last_bar_blocks_fill_even_with_enough_coverage() -> None:
    calc = _calc(make_klines(T0, [100.0] * 15))  # 15/16 = 93.75%，但缺窗口末那根
    assert calc.values is None
    assert calc.reason == "last_kline_missing"


def test_duplicates_misaligned_and_bad_inputs() -> None:
    klines = make_klines(T0, [100.0] * 16)
    odd = Kline(open_ms=T0 + 7, open=1.0, high=9e9, low=1e-9, close=1.0)
    calc = _calc((*klines, *klines, odd))
    assert calc.used == 16
    assert calc.values is not None
    assert calc.values.mfe_pct == 0.0
    bad = compute_outcome(
        price=0.0, triggered_ms=T0, window_h=4, klines=klines, now_ms=T0 * 2, min_coverage_pct=90.0
    )
    assert bad.reason == "bad_price"


@pytest.mark.parametrize("seed", range(40))
def test_property_mfe_ge_ret_ge_mae(seed: int) -> None:
    rng = random.Random(seed)  # noqa: S311 - 测试数据，不是密码学用途
    price = rng.uniform(0.001, 500.0)
    level = price
    closes: list[float] = []
    for _ in range(16):
        level *= 1 + rng.uniform(-0.2, 0.2)
        closes.append(level)
    klines = make_klines(T0, closes, wick_pct=rng.uniform(0.0, 5.0))
    calc = compute_outcome(
        price=price,
        triggered_ms=T0 - rng.randrange(0, M15),
        window_h=4,
        klines=klines,
        now_ms=T0 + 6 * HOUR_MS,
        min_coverage_pct=90.0,
    )
    assert calc.values is not None
    assert calc.values.mfe_pct >= calc.values.ret_pct >= calc.values.mae_pct


# ---------------------------------------------------------------- backfill（带仓储与采集器）


@pytest.fixture
def repo(tmp_path: Path) -> Iterator[SqueezeRepo]:
    repo = SqueezeRepo(create_db_engine(f"sqlite:///{tmp_path / 'a.db'}"))
    yield repo
    repo.close()


def _signal(
    repo: SqueezeRepo,
    *,
    exchange: str = "binance",
    inst_id: str = "AAAUSDT",
    triggered_ms: int = T0,
) -> int:
    run_id = repo.save_run(
        RunRecord(
            started_ms=T0,
            finished_ms=T0,
            rule_version="v0.1",
            universe_binance=0,
            universe_okx=0,
            deep_binance=0,
            deep_okx=0,
            errors=(),
        )
    )
    draft = SignalDraft(
        exchange=exchange,  # type: ignore[arg-type]
        sym="AAA",
        inst_id=inst_id,
        stage_code="STEALTH",
        score=60,
        price=100.0,
        triggered_ms=triggered_ms,
        snapshot_json="{}",
    )
    return repo.insert_signals(run_id, [draft])[0]


def _collector(hours: int, **kwargs: object) -> FakeCollector:
    klines = make_klines(T0, [100.0 + i for i in range(hours * 4)])
    return FakeCollector(name="binance", klines={"AAAUSDT": klines}, **kwargs)  # type: ignore[arg-type]


async def test_nothing_is_filled_before_the_window_is_due(
    repo: SqueezeRepo, rules: SqueezeRules
) -> None:
    _signal(repo)
    collector = _collector(80)
    now = T0 + 4 * HOUR_MS + 14 * 60_000
    report = await backfill(repo, {"binance": collector}, rules.signals, now_ms=now, cfg=CFG)
    assert (report.filled, report.skipped, report.errors) == (0, 0, ())
    assert collector.calls == []
    assert repo.recent_signals(1)[0].outcomes == ()


async def test_due_windows_filled_once_with_one_fetch(
    repo: SqueezeRepo, rules: SqueezeRules
) -> None:
    _signal(repo)
    collector = _collector(80)
    now = T0 + 24 * HOUR_MS + 15 * 60_000
    report = await backfill(repo, {"binance": collector}, rules.signals, now_ms=now, cfg=CFG)
    assert report.filled == 2
    assert collector.calls == [("fetch_klines_15m", ("AAAUSDT", T0, T0 + 24 * HOUR_MS))]
    stored = repo.recent_signals(1)[0]
    h4, h24 = stored.outcome(4), stored.outcome(24)
    assert h4 is not None
    assert h24 is not None
    assert h4.ret_pct == 15.0  # 第 16 根收盘 115
    assert h24.ret_pct == 95.0
    assert (h4.filled_ms, stored.outcome(48)) == (now, None)

    again = await backfill(repo, {"binance": collector}, rules.signals, now_ms=now, cfg=CFG)
    assert again.filled == 0
    assert len(collector.calls) == 1  # 已回填的窗口不再请求


async def test_gap_is_skipped_and_retried_later(repo: SqueezeRepo, rules: SqueezeRules) -> None:
    _signal(repo)
    gappy = FakeCollector(name="binance", klines={"AAAUSDT": make_klines(T0, [100.0] * 10)})
    now = T0 + 5 * HOUR_MS
    report = await backfill(repo, {"binance": gappy}, rules.signals, now_ms=now, cfg=CFG)
    assert (report.filled, report.skipped) == (0, 1)
    assert repo.recent_signals(1)[0].outcomes == ()
    full = _collector(5)
    report = await backfill(repo, {"binance": full}, rules.signals, now_ms=now, cfg=CFG)
    assert report.filled == 1


async def test_collector_failure_and_missing_collector_are_reported(
    repo: SqueezeRepo, rules: SqueezeRules
) -> None:
    _signal(repo)
    _signal(repo, exchange="okx", inst_id="AAA-USDT-SWAP")
    failing = _collector(5, fail=frozenset({"fetch_klines_15m"}))
    now = T0 + 5 * HOUR_MS
    report = await backfill(repo, {"binance": failing}, rules.signals, now_ms=now, cfg=CFG)
    assert report.filled == 0
    assert len(report.errors) == 2
    assert any("AAAUSDT" in e for e in report.errors)
    assert any("okx" in e for e in report.errors)


async def test_give_up_and_per_round_limit(repo: SqueezeRepo, rules: SqueezeRules) -> None:
    for _ in range(3):
        _signal(repo)
    collector = _collector(5)
    now = T0 + 5 * HOUR_MS
    limited = BackfillConfig(give_up_h=48.0, max_signals=2)
    report = await backfill(repo, {"binance": collector}, rules.signals, now_ms=now, cfg=limited)
    assert report.filled == 2
    assert len(collector.calls) == 2

    late = FakeCollector(name="binance", klines={})
    report = await backfill(repo, {"binance": late}, rules.signals, now_ms=ALL_EXPIRED, cfg=CFG)
    assert (report.filled, report.skipped, report.given_up) == (0, 0, 2 * 3 + 4)
    assert len(late.calls) == 3
    report = await backfill(repo, {"binance": late}, rules.signals, now_ms=ALL_EXPIRED, cfg=CFG)
    assert len(late.calls) == 3  # 全部窗口都放弃了，不再请求


# ---------------------------------------------------------------- R-01：预算、分所并发、熔断


class _StuckCollector(FakeCollector):
    """K 线请求永远不返回（模拟网络黑洞）。"""

    async def fetch_klines_15m(self, inst_id: str, start_ms: int, end_ms: int) -> list[Kline]:
        self.calls.append(("fetch_klines_15m", (inst_id, start_ms, end_ms)))
        await asyncio.Event().wait()
        return []


async def test_stuck_exchange_is_cut_off_by_budget_and_the_other_is_filled(
    repo: SqueezeRepo, rules: SqueezeRules
) -> None:
    _signal(repo)
    _signal(repo)
    _signal(repo, exchange="okx", inst_id="AAA-USDT-SWAP")
    stuck = _StuckCollector(name="binance")
    okx = FakeCollector(
        name="okx", klines={"AAA-USDT-SWAP": make_klines(T0, [100.0 + i for i in range(20)])}
    )
    cfg = BackfillConfig(give_up_h=48.0, max_signals=100, budget_s=0.05)
    report = await asyncio.wait_for(
        backfill(
            repo, {"binance": stuck, "okx": okx}, rules.signals, now_ms=T0 + 5 * HOUR_MS, cfg=cfg
        ),
        timeout=5,
    )
    assert report.filled == 1  # OKX 的 4h 窗口照常回填
    assert len(stuck.calls) == 1  # 同一所串行：第一条卡住后没有再发第二条
    (error,) = report.errors
    assert error.startswith("binance")
    assert "超时" in error


class _SlowCleanupCollector(_StuckCollector):
    """被取消后还要一小会儿才收得完（连接归还之类）。"""

    entered: asyncio.Event
    cleaned = False

    async def fetch_klines_15m(self, inst_id: str, start_ms: int, end_ms: int) -> list[Kline]:
        self.entered.set()
        try:
            return await super().fetch_klines_15m(inst_id, start_ms, end_ms)
        finally:
            await asyncio.sleep(0.01)
            self.cleaned = True


async def test_cancelled_backfill_waits_for_its_own_tasks(
    repo: SqueezeRepo, rules: SqueezeRules
) -> None:
    """停机打断时：外层一返回就会关客户端、关库，子任务不能还在后面收尾。"""
    _signal(repo)
    slow = _SlowCleanupCollector(name="binance")
    slow.entered = asyncio.Event()
    running = asyncio.create_task(
        backfill(repo, {"binance": slow}, rules.signals, now_ms=T0 + 5 * HOUR_MS, cfg=CFG)
    )
    await asyncio.wait_for(slow.entered.wait(), timeout=5)
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running
    assert slow.cleaned is True


async def test_consecutive_failures_trip_the_breaker_for_that_exchange(
    repo: SqueezeRepo, rules: SqueezeRules
) -> None:
    for _ in range(5):
        _signal(repo)
    failing = _collector(5, fail=frozenset({"fetch_klines_15m"}))
    cfg = BackfillConfig(give_up_h=48.0, max_signals=100, max_consecutive_failures=2)
    report = await backfill(
        repo, {"binance": failing}, rules.signals, now_ms=T0 + 5 * HOUR_MS, cfg=cfg
    )
    assert len(failing.calls) == 2
    assert report.filled == 0
    assert any("连续 2 条" in e and "跳过其余 3 条" in e for e in report.errors)


def test_backfill_config_validates_limits() -> None:
    with pytest.raises(ValueError, match="budget_s"):
        BackfillConfig(give_up_h=1.0, max_signals=1, budget_s=0)
    with pytest.raises(ValueError, match="max_consecutive_failures"):
        BackfillConfig(give_up_h=1.0, max_signals=1, max_consecutive_failures=0)


# ---------------------------------------------------------------- R-10：放弃要留痕


async def test_giving_up_is_logged_and_persisted_exactly_once(
    repo: SqueezeRepo, rules: SqueezeRules, caplog: pytest.LogCaptureFixture
) -> None:
    signal_id = _signal(repo)
    late = FakeCollector(name="binance", klines={})
    caplog.set_level(logging.WARNING)
    # 4h 窗口刚过放弃期限，其余窗口还没到
    just_past = T0 + (4 + 48) * HOUR_MS + 16 * 60_000
    report = await backfill(repo, {"binance": late}, rules.signals, now_ms=just_past, cfg=CFG)
    assert report.given_up == 1
    given_up = [r for r in caplog.records if r.getMessage() == "backfill_given_up"]
    assert len(given_up) == 1
    assert given_up[0].ctx["signal_id"] == signal_id  # type: ignore[attr-defined]
    assert given_up[0].ctx["window_h"] == 4  # type: ignore[attr-defined]
    assert repo.given_up_windows(0) == frozenset({(signal_id, 4)})
    assert any("放弃" in e for e in report.errors)

    caplog.clear()
    again = await backfill(repo, {"binance": late}, rules.signals, now_ms=just_past, cfg=CFG)
    assert again.given_up == 0
    assert [r for r in caplog.records if r.getMessage() == "backfill_given_up"] == []


async def test_last_window_give_up_is_still_noticed_after_the_horizon(
    repo: SqueezeRepo, rules: SqueezeRules
) -> None:
    signal_id = _signal(repo)
    empty = FakeCollector(name="binance")
    report = await backfill(repo, {"binance": empty}, rules.signals, now_ms=ALL_EXPIRED, cfg=CFG)
    assert report.given_up == 4
    assert repo.given_up_windows(0) == frozenset((signal_id, w) for w in (4, 24, 48, 72))


def test_expired_windows_are_exactly_those_never_retried(
    repo: SqueezeRepo, rules: SqueezeRules
) -> None:
    """页面据此写「数据不全，已放弃回填」：有结果的不算，还会再试的也不算。"""
    signal_id = _signal(repo)
    repo.save_outcome(signal_id, 4, OutcomeValues(1.0, 2.0, -1.0, T0 + 5 * HOUR_MS))
    (signal,) = repo.recent_signals(1)
    deadline = T0 + (24 + 48) * HOUR_MS + 15 * 60_000

    def expired(now_ms: int) -> tuple[int, ...]:
        return expired_windows(signal, rules.signals, now_ms, CFG.give_up_h)

    assert expired(T0 + 25 * HOUR_MS) == ()
    assert expired(deadline) == ()  # 期限当刻还会再试一次
    assert expired(deadline + 1) == (24,)
    # 早过了回看期、库里也没有放弃标记的老信号：同样说清楚不会再有结果。
    assert expired(T0 + 60 * 24 * HOUR_MS) == (24, 48, 72)
    assert repo.given_up_windows(0) == frozenset()
