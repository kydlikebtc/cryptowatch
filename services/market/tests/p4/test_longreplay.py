"""长回放：真实计算器跑虚构行情，守住确定性、前缀不变、投毒、窗口等价与「没有就说没有」。"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from itertools import pairwise
from pathlib import Path

import pytest

from market.domain_p2 import Timeframe
from market.p4._exchange_io import ExchangeFileError
from market.p4._longframes import BarKey, Freshness, LongFrames, LongSeries, keep_windows
from market.p4._replay_rows import RowTaker, StepRows, steps
from market.p4.longreplay import (
    ReplayRules,
    load_long_series,
    replay_times,
    run_long_replay,
)
from market.rules.p2 import load_sentinel_rules, load_structure_rules
from market.runtime.p2.calcs import default_calcs
from market.runtime.p2.runner import Runner
from market.runtime.tuning import Tuning
from quant.exchange import (
    EVENTS_FILE,
    MANIFEST_FILE,
    METRICS_FILE,
    PIVOTS_FILE,
    SUMMARY_FILE,
    ReplaySummary,
    decode_event,
    decode_metric,
    decode_pivot,
    dump_manifest,
    lines_checksum,
    parse_summary,
)
from quant.factors.metrics import metric_spec
from quant.series import DAY_MS, HOUR_MS, Point

from .long_world import World, build_world, write_export

FILES = (EVENTS_FILE, METRICS_FILE, PIVOTS_FILE, SUMMARY_FILE)


@dataclass(frozen=True)
class Done:
    """一次跑完的长回放。"""

    out: Path
    summary: ReplaySummary

    def lines(self, name: str) -> list[str]:
        return (self.out / name).read_text(encoding="utf-8").splitlines()


@pytest.fixture(scope="session")
def world() -> World:
    return build_world()


@pytest.fixture(scope="session")
def rules() -> ReplayRules:
    return ReplayRules(load_structure_rules(), load_sentinel_rules(), Tuning())


Replay = Callable[[World], Done]


@pytest.fixture(scope="session")
def replay(rules: ReplayRules, tmp_path_factory: pytest.TempPathFactory) -> Replay:
    def run(world: World) -> Done:
        base = tmp_path_factory.mktemp("long")
        write_export(base / "in", world)
        series = load_long_series(base / "in", rules.structure)
        return Done(
            base / "out", run_long_replay(series, default_calcs(), rules, base / "out")
        )  # fmt: skip

    return run


@pytest.fixture(scope="session")
def full(world: World, replay: Replay) -> Done:
    return replay(world)


def test_products_are_complete_and_match_the_summary(full: Done) -> None:
    assert {p.name for p in full.out.iterdir()} == set(FILES)
    text = (full.out / SUMMARY_FILE).read_text(encoding="utf-8")
    assert parse_summary(text) == full.summary
    for name, product in full.summary.files.items():
        lines = full.lines(name)
        assert (len(lines), lines_checksum(lines)) == (product.rows, product.checksum)
    assert sum(full.summary.events.values()) == full.summary.files[EVENTS_FILE].rows
    assert full.summary.rule_versions == {
        "structure": "structure-rules-v1", "sentinels": "sentinel-rules-v2",
    }  # fmt: skip


def test_products_carry_the_dev_region_mark_of_the_export(
    world: World, rules: ReplayRules, full: Done, tmp_path: Path
) -> None:
    """越界标记按回放自己的末时刻判：恰好等于开发区终点不算，晚一毫秒就算；旧导出没有就留空。"""
    assert (full.summary.dev_end_ms, full.summary.past_dev_end) == (None, None)
    short = world.cut(world.first_ms + 4 * DAY_MS)
    write_export(tmp_path / "in", short)
    series = load_long_series(tmp_path / "in", rules.structure)
    last = replay_times(series, rules)[-1]
    for name, end_ms, past in (("at", last, False), ("over", last - 1, True)):
        marked = replace(series, dev_end_ms=end_ms)
        summary = run_long_replay(marked, default_calcs(), rules, tmp_path / name)
        assert (summary.dev_end_ms, summary.past_dev_end) == (end_ms, past)


def test_series_take_the_dev_region_end_from_the_manifest(
    world: World, rules: ReplayRules, tmp_path: Path
) -> None:
    short = world.cut(world.first_ms + 4 * DAY_MS)
    manifest = write_export(tmp_path, short)
    marked = manifest.model_copy(update={"dev_end_ms": manifest.to_ms, "past_dev_end": False})
    (tmp_path / MANIFEST_FILE).write_text(dump_manifest(marked), encoding="utf-8")
    assert load_long_series(tmp_path, rules.structure).dev_end_ms == manifest.to_ms


def test_the_sample_world_exercises_the_rules(full: Done) -> None:
    """虚构行情要真的触发各类结构事件，下面的不变量测试才有意义。"""
    assert {"box_breakout", "cvd_divergence", "pivot_confirmed", "target_hit"} <= set(
        full.summary.events
    )
    assert set(full.summary.pivots) == {"small", "mid"}


def test_events_carry_replay_source_and_price(full: Done) -> None:
    events = [decode_event(line) for line in full.lines(EVENTS_FILE)]
    assert {event.source for event in events} == {"replay"}
    assert all(event.price is not None for event in events)
    assert [event.ts_ms for event in events] == sorted(event.ts_ms for event in events)
    assert len({event.event_id for event in events}) == len(events)


def test_metrics_are_registered_hourly_points(full: Done) -> None:
    lines = [decode_metric(line) for line in full.lines(METRICS_FILE)]
    for line in lines:
        assert metric_spec(line.metric).name == line.metric
        assert line.point.ts_ms % HOUR_MS == 0
        assert line.point.avail_ms == line.point.ts_ms
    assert len({(line.metric, line.point.ts_ms) for line in lines}) == len(lines)
    assert "p2.trap.net_share" not in {line.metric for line in lines}


def test_pivots_are_all_there_not_just_the_last_five(full: Done) -> None:
    pivots = [decode_pivot(line) for line in full.lines(PIVOTS_FILE)]
    small = [p for p in pivots if p.level == "small"]
    assert len(small) > 5
    assert all(a.kind != b.kind for a, b in pairwise(small)), "高低交替"
    confirmed = {e.ts_ms for e in map(decode_event, full.lines(EVENTS_FILE))
                 if e.rule_id == "pivot_confirmed"}  # fmt: skip
    assert confirmed <= {p.confirmed_ms for p in pivots}


# ---------------------------------------------------------------- 不变量
def test_two_runs_are_byte_identical(world: World, full: Done, replay: Replay) -> None:
    again = replay(world)
    for name in FILES:
        assert (again.out / name).read_bytes() == (full.out / name).read_bytes()


def _until(lines: Sequence[str], decode: Callable[[str], int], end_ms: int) -> list[str]:
    return [line for line in lines if decode(line) <= end_ms]


STAMPS: dict[str, Callable[[str], int]] = {
    EVENTS_FILE: lambda line: decode_event(line).ts_ms,
    METRICS_FILE: lambda line: decode_metric(line).point.ts_ms,
    PIVOTS_FILE: lambda line: decode_pivot(line).confirmed_ms,
}


@pytest.mark.parametrize("hour", [24 * 17, 24 * 25 + 5])
def test_cutting_the_data_gives_a_prefix(
    world: World, full: Done, replay: Replay, hour: int
) -> None:
    end_ms = world.first_ms + hour * HOUR_MS
    short = replay(world.cut(end_ms))
    for name, stamp in STAMPS.items():
        assert short.lines(name) == _until(full.lines(name), stamp, end_ms)
        assert short.lines(name), "前缀不能是空的，否则什么也没证明"


def test_poisoning_the_future_changes_nothing_before(
    world: World, full: Done, replay: Replay
) -> None:
    after_ms = world.first_ms + 20 * 24 * HOUR_MS
    poisoned = replay(world.poisoned(after_ms))
    for name, stamp in STAMPS.items():
        assert _until(poisoned.lines(name), stamp, after_ms) == (
            _until(full.lines(name), stamp, after_ms)
        )
        assert poisoned.lines(name) != full.lines(name)


def _rows(
    series: LongSeries, rules: ReplayRules, keep: Mapping[Timeframe, int] | None
) -> list[StepRows]:  # fmt: skip
    frames = LongFrames(series, rules.structure, Freshness.of(rules.tuning), keep)
    runner = Runner(default_calcs(), rules.structure, rules.sentinels, series.symbol)
    taker = RowTaker(rules.structure)
    times = replay_times(series, rules)
    return [taker.take(*step) for step in steps(runner, frames, times)]


def test_rolling_window_equals_full_history(rules: ReplayRules, tmp_path: Path) -> None:
    """只给最近一段历史是为了跑得完，结果必须与给全量时逐行相同。

    这里用的窗口比实际的还短 14 天（只剩规则最长基线加 1 天），条件更严。
    """
    long = build_world(days=50, seed=5)
    write_export(tmp_path / "in", long)
    series = load_long_series(tmp_path / "in", rules.structure)
    actual = keep_windows(rules.structure, rules.sentinels, rules.tuning)
    recent = actual["4h"] - 14 * DAY_MS
    assert long.end_ms - long.first_ms > recent * 1.4, "行情要明显比窗口长"
    keep = {**actual, "15m": recent, "1h": recent, "4h": recent}
    assert _rows(series, rules, keep) == _rows(series, rules, None)


# ---------------------------------------------------------------- 没有就说没有
def test_rules_without_history_are_listed_with_reasons(full: Done) -> None:
    gaps = {gap.rule_id: gap.reason for gap in full.summary.skipped_rules}
    assert set(gaps) == {
        "liq_burst", "basis_extreme", "new_trap", "trap_state", "maxpain_shift", "data_health",
        "macro_upcoming", "macro_reaction", "onchain_loss", "stablecoin_shift",
    }  # fmt: skip
    assert "经济日历" in gaps["macro_upcoming"]
    assert "日度宏观数据" in gaps["onchain_loss"]
    assert "强平" in gaps["liq_burst"]
    assert "binance 没有 OI 历史" in gaps["new_trap"]
    assert "bybit K 线不带主动买卖量" in gaps["new_trap"]
    assert not set(gaps) & set(full.summary.events)
    partly = {gap.rule_id for gap in full.summary.partly_skipped_rules}
    assert partly == {"price_spike", "spot_cvd_extreme"}


def test_limits_name_what_is_never_produced(full: Done) -> None:
    text = "\n".join(full.summary.limits)
    assert "箱内成交量分布" in text
    assert "p2.trap.net_share" in text
    assert "p2.wave.phase" not in text


def test_traps_work_once_a_venue_has_both_inputs(world: World, replay: Replay) -> None:
    """同一场所既有买卖量又有 OI 时，套单规则照常跑，不再列为跳过。"""
    done = replay(replace(world, oi={"binance": world.oi["bybit"]}))
    skipped = {gap.rule_id for gap in done.summary.skipped_rules}
    assert not {"new_trap", "trap_state"} & skipped
    assert done.summary.events.get("new_trap", 0) > 0
    assert any("bybit" in limit for limit in done.summary.limits)


def test_net_share_needs_every_venue(world: World, replay: Replay) -> None:
    oi = world.oi["bybit"]
    short = replace(world, oi={"binance": oi, "bybit": oi, "okx": oi}).cut(
        world.first_ms + 15 * 24 * HOUR_MS
    )
    assert replay(short).summary.metrics["p2.trap.net_share"] > 0


def test_short_oi_history_is_called_out(world: World, replay: Replay) -> None:
    oi = tuple(p for p in world.oi["bybit"] if p.ts_ms < world.first_ms + 72 * HOUR_MS)
    done = replay(replace(world, oi={"binance": oi}).cut(world.first_ms + 6 * 24 * HOUR_MS))
    reasons = {gap.rule_id: gap.reason for gap in done.summary.skipped_rules}
    assert "binance OI 历史不足 10 天" in reasons["new_trap"]


def test_hours_before_the_first_quarter_have_no_price(
    world: World, rules: ReplayRules, tmp_path: Path
) -> None:
    """15m 比 1h 晚开始时，早段照常推进但没有现价：要写进汇总，不能悄悄少掉。"""
    write_export(tmp_path / "in", world.cut(world.first_ms + 12 * DAY_MS))
    series = load_long_series(tmp_path / "in", rules.structure)
    key: BarKey = ("binance", "perp", "15m")
    since = world.first_ms + 6 * DAY_MS
    late = tuple(bar for bar in series.bars[key] if bar.open_ms >= since)
    late_series = replace(series, bars={**series.bars, key: late})
    summary = run_long_replay(late_series, default_calcs(), rules, tmp_path / "out")
    assert any("15m K 线从 2026-11-12T00:00Z 才开始" in limit for limit in summary.limits)
    lines = (tmp_path / "out" / EVENTS_FILE).read_text(encoding="utf-8").splitlines()
    early = [e for e in map(decode_event, lines) if e.ts_ms < since]
    assert early
    assert all(event.price is None for event in early)


def test_dvol_history_feeds_the_booster(world: World, replay: Replay) -> None:
    """DVOL 分位要一年的日度点；给够了就有，且不看未来。"""
    days = 260
    older = tuple(
        Point(world.first_ms - d * 24 * HOUR_MS, world.first_ms - d * 24 * HOUR_MS, 40.0 + d, None)
        for d in range(days, 0, -1)
    )
    short = world.cut(world.first_ms + 3 * 24 * HOUR_MS)
    done = replay(replace(short, dvol=(*older, *short.dvol)))
    assert done.summary.metrics["p2.booster.O_dvol_pct"] == 72


# ---------------------------------------------------------------- 失败路径
def test_out_directory_must_be_empty(world: World, rules: ReplayRules, tmp_path: Path) -> None:
    write_export(tmp_path, world.cut(world.first_ms + 24 * HOUR_MS))
    series = load_long_series(tmp_path, rules.structure)
    with pytest.raises(ExchangeFileError, match="非空"):
        run_long_replay(series, default_calcs(), rules, tmp_path)


def test_calculator_errors_are_not_swallowed(
    world: World, rules: ReplayRules, tmp_path: Path
) -> None:
    def boom(*_: object) -> None:
        raise RuntimeError("坏了")

    write_export(tmp_path / "in", world.cut(world.first_ms + 24 * HOUR_MS))
    series = load_long_series(tmp_path / "in", rules.structure)
    calcs = replace(default_calcs(), step_divergence=boom)  # type: ignore[arg-type]
    with pytest.raises(RuntimeError, match="坏了"):
        run_long_replay(series, calcs, rules, tmp_path / "out")
    assert not list((tmp_path / "out").iterdir()), "失败时不留任何产物"


def test_summary_json_is_plain_and_clock_free(full: Done) -> None:
    payload = json.loads((full.out / SUMMARY_FILE).read_text(encoding="utf-8"))
    assert not [key for key in payload if "created" in key or "built" in key]
