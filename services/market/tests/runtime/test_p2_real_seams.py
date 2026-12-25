"""集成缝合：真实计算器 + 真实规则 + 真实哨兵引擎，接到运行时的回放、重建与线上流水线上。

其余运行时测试都用替身验证编排；这里只验证「接起来之后」的几条缝：
- 历史回放在真实计算器下可重复、不读未来、事件不重复且都带上下文行；
- 线上一轮给出的快照能让全部 15 条规则求值（数据种类齐全、没有一条抛异常），
  只在线上有数据的规则（数据源健康、基差档位）真的能经引擎出事件；
- range / pivots / sentinels 三个块与带 P2 条目的 ladder-1.1 都过契约；
- 状态落库再读回与内存里的逐项相等。
"""

from __future__ import annotations

import io
import json
import math
from collections import Counter
from collections.abc import Iterator
from dataclasses import replace
from typing import Any

import pytest

from contract import LadderBlock, PivotsBlock, RangeBlock, SentinelsBlock, samples
from market.calc.ladder import build_ladder_block
from market.domain import Bar1m, MarketKind, SourceHealth, Venue
from market.domain_p2 import ExpiryStat, LiqBucket
from market.rules import MarketRules
from market.rules.structure_model import StructureRules
from market.runtime.barcache import BarCache
from market.runtime.history_replay import ReplayWindow, run_history_replay
from market.runtime.p2.bootstrap import Bootstrap
from market.runtime.p2.calcs import Calcs, default_calcs
from market.runtime.p2.live import LiveFrames, LiveParams
from market.runtime.p2.pipeline import P2Inputs, P2Pipeline
from market.runtime.p2.runner import Runner
from market.runtime.p2.states import load_states
from market.runtime.tuning import Tuning
from market.sentinel.registry import Registry, RuleSpec
from market.sentinel.types import RULE_IDS, Candidate, EngineCfg, RuleCfg, Snapshot
from market.storage import StorageError
from market.storage.repo import MarketRepo, open_repo

MIN = 60_000
HOUR = 60 * MIN
DAY = 24 * HOUR
T0 = 1_797_120_000_000  # 2026-12-13 00:00 UTC：整 4H / 1H / 日线边界
MINUTES = 8 * 1440
END = T0 + MINUTES * MIN
CUT_MIN = 5 * 1440 + 400
SERIES: tuple[tuple[Venue, MarketKind], ...] = (
    ("binance", "perp"), ("binance", "spot"), ("bybit", "perp"), ("okx", "perp"),
    ("coinbase", "spot"),
)  # fmt: skip
_LEVELS = (97_000.0, 100_200.0, 98_400.0, 94_800.0, 97_600.0, 101_000.0)
_STAY_MIN = 1_800  # 每个价位平台停留 30 小时
_RAMP_MIN = 360  # 用 6 小时走到下一个平台


def _level(minute: int) -> float:
    """分段路径：在一个平台上停留，再用几小时线性走到下一个平台（走出箱体、破位、拐点）。"""
    leg = _STAY_MIN + _RAMP_MIN
    index, offset = divmod(minute, leg)
    here = _LEVELS[index % len(_LEVELS)]
    if offset < _STAY_MIN:
        return here
    there = _LEVELS[(index + 1) % len(_LEVELS)]
    return here + (there - here) * (offset - _STAY_MIN) / _RAMP_MIN


def price_at(minute: int) -> float:
    """平台价位上叠两层摆动：4H / 1H 上都有来回，幅度够成箱又不至于自己破位。"""
    return _level(minute) + 320 * math.sin(minute / 95) + 140 * math.sin(minute / 23)


def bar_1m(venue: Venue, market: MarketKind, minute: int) -> Bar1m:
    opened, closed = price_at(minute), price_at(minute + 1)
    volume = 20.0 + 6.0 * math.sin(minute / 310)
    share = 0.62 if closed >= opened else 0.38
    return Bar1m(
        venue, market, "BTC", T0 + minute * MIN, opened, max(opened, closed) + 4,
        min(opened, closed) - 4, closed, volume, volume * share, volume * (1 - share),
    )  # fmt: skip


def seeded(minutes: int) -> MarketRepo:
    store = open_repo("sqlite://")
    for venue, market in SERIES:
        store.upsert_bars_1m([bar_1m(venue, market, m) for m in range(minutes)])
    return store


@pytest.fixture(scope="module")
def full_repo() -> Iterator[MarketRepo]:
    store = seeded(MINUTES)
    yield store
    store.close()


@pytest.fixture(scope="module")
def cut_repo() -> Iterator[MarketRepo]:
    store = seeded(CUT_MIN)
    yield store
    store.close()


def replay(
    store: MarketRepo, rules: StructureRules, cfg: EngineCfg
) -> tuple[bytes, dict[str, Any]]:
    out = io.StringIO()
    window = ReplayWindow(T0, END, 15)
    summary = run_history_replay(store, default_calcs(), rules, cfg, "BTC", window, Tuning(), out)
    return out.getvalue().encode(), summary


# ---------------------------------------------------------------- 历史回放（真实计算器）
@pytest.fixture(scope="module")
def full_run(
    full_repo: MarketRepo, structure_rules: StructureRules, sentinel_cfg: EngineCfg
) -> tuple[bytes, dict[str, Any]]:
    return replay(full_repo, structure_rules, sentinel_cfg)


def test_real_replay_finds_structure_and_fires_each_structure_rule_once_per_thing(
    full_run: tuple[bytes, dict[str, Any]],
) -> None:
    raw, summary = full_run
    rows = [json.loads(line) for line in raw.decode().splitlines()]
    kinds = Counter(row["type"] for row in rows)
    assert kinds["box"] > 0
    assert kinds["wave"] > 0
    assert kinds["pivot"] > 0
    events = [row["event"] for row in rows if row["type"] == "event"]
    fired = {event["rule_id"] for event in events}
    assert {"box_breakout", "wave_phase", "pivot_confirmed"} <= fired
    assert summary["events"]["duplicates"] == 0
    assert len({event["id"] for event in events}) == len(events)
    assert len({(event["dedup_key"], event["ts_ms"]) for event in events}) == len(events)
    assert all(event["context"] for event in events), "每条事件都带上下文行"
    assert all(len(event["id"]) == 16 for event in events)
    # 没有历史数据的规则写在汇总里，而不是悄悄不触发
    assert {"liq_burst", "basis_extreme", "maxpain_shift", "data_health"} <= set(
        summary["skipped_rules"]
    )
    assert {"macro_upcoming", "macro_reaction", "onchain_loss", "stablecoin_shift"} <= set(
        summary["skipped_rules"]
    )  # 另一份规则文件
    assert set(summary["starved_rules"]) == {"new_trap", "trap_state"}  # 库里没有 OI 历史
    assert summary["boxes"]["1h"]["count"] > 0


def test_real_replay_is_byte_identical_across_runs(
    full_repo: MarketRepo, structure_rules: StructureRules, sentinel_cfg: EngineCfg,
    full_run: tuple[bytes, dict[str, Any]],
) -> None:  # fmt: skip
    again, _ = replay(full_repo, structure_rules, sentinel_cfg)
    assert again == full_run[0]


def test_real_replay_of_a_cut_database_is_a_prefix_of_the_full_run(
    cut_repo: MarketRepo, structure_rules: StructureRules, sentinel_cfg: EngineCfg,
    full_run: tuple[bytes, dict[str, Any]],
) -> None:  # fmt: skip
    """无未来函数：库里只有 T 之前的数据时，回放结果就是全量回放里 ts ≤ T 的那一段。"""
    cut_ms = T0 + CUT_MIN * MIN
    full = full_run[0].decode().splitlines()[:-1]
    partial_raw, _ = replay(cut_repo, structure_rules, sentinel_cfg)
    partial = partial_raw.decode().splitlines()[:-1]
    assert 0 < len(partial) < len(full)
    assert partial == [line for line in full if json.loads(line)["ts_ms"] <= cut_ms]
    assert partial == full[: len(partial)]
    assert any(json.loads(line)["type"] == "event" for line in partial)


# ---------------------------------------------------------------- 线上一轮（真实计算器）
class Spy:
    """包住真实注册表：记下每条规则被求值的次数与抛出的异常。"""

    def __init__(self, calcs: Calcs) -> None:
        self.calls: Counter[str] = Counter()
        self.errors: list[tuple[str, str]] = []
        self.snapshots: list[Snapshot] = []
        self.registry = Registry(self._wrap(spec) for spec in calcs.registry.specs)
        real = calcs.evaluate_rules

        def evaluate(snapshot: Snapshot, prev: Any, cfg: Any, registry: Any) -> list[Candidate]:
            self.snapshots.append(snapshot)
            return real(snapshot, prev, cfg, registry)

        self.calcs = replace(calcs, registry=self.registry, evaluate_rules=evaluate)

    def _wrap(self, spec: RuleSpec) -> RuleSpec:
        def evaluate(snapshot: Snapshot, prev: Snapshot | None, cfg: RuleCfg) -> list[Candidate]:
            self.calls[spec.rule_id] += 1
            try:
                return spec.evaluate(snapshot, prev, cfg)
            except Exception as exc:
                self.errors.append((spec.rule_id, repr(exc)))
                raise

        return replace(spec, evaluate=evaluate)


class Rig:
    """真实计算器装成的线上流水线：先从零重建到 `END`，之后每次 `run` 就是线上一轮。"""

    def __init__(self, store: MarketRepo, rules: StructureRules, cfg: EngineCfg) -> None:
        self.store, self.rules = store, rules
        self.spy = Spy(default_calcs())
        calcs = self.spy.calcs
        params = LiveParams(
            perp_start_ms=lambda now_ms: now_ms - 30 * DAY, side_window_days=45,
            htf_limits={"1d": 400, "1w": 200}, dvol_stale_ms=HOUR,
        )  # fmt: skip
        self.pipeline = P2Pipeline(
            Runner(calcs, rules, cfg, "BTC"), store,
            LiveFrames(store, rules, "BTC", BarCache(store), params),
        )  # fmt: skip
        restored = Bootstrap(Runner(calcs, rules, cfg, "BTC"), store, Tuning()).restore(END)
        assert restored is not None
        self.restored = restored
        self.pipeline.adopt(restored)
        self.spy.calls.clear()
        self.spy.snapshots.clear()


@pytest.fixture(scope="module")
def rig(structure_rules: StructureRules, sentinel_cfg: EngineCfg) -> Iterator[Rig]:
    store = seeded(MINUTES)
    yield Rig(store, structure_rules, sentinel_cfg)
    store.close()


def _inputs(now_ms: int, *, alert: str = "none", down_since_ms: int | None = None) -> P2Inputs:
    derivatives = samples.build_derivatives_block()
    basis = derivatives.basis.model_copy(update={"alert": alert})
    ok = down_since_ms is None
    health = (
        SourceHealth("binance.rest", ok=True, last_ok_ms=now_ms),
        SourceHealth("okx.rest", ok=ok, last_ok_ms=now_ms if ok else down_since_ms),
    )
    return P2Inputs(
        now_ms, price_at(MINUTES), samples.build_market_block(),
        derivatives.model_copy(update={"basis": basis}), samples.build_options_block(),
        options_fresh=True, health=health,
    )  # fmt: skip


def test_live_round_gives_every_rule_a_snapshot_it_can_evaluate(rig: Rig) -> None:
    now_ms = END + 30_000
    options = samples.build_options_block()
    rig.store.insert_expiry_stats(
        [ExpiryStat("BTC", now_ms - DAY, row.expiry, row.max_pain, row.oi_btc)
         for row in options.expiries]
    )  # fmt: skip
    rig.store.upsert_liq_buckets(
        [LiqBucket("binance", "BTC", END - (m + 1) * MIN, 4e4, 3e4, 2, True, True)
         for m in range(3 * 1440)]
    )  # fmt: skip

    result = rig.pipeline.run(_inputs(now_ms))

    assert result.failed == ()
    snapshot = rig.spy.snapshots[-1]
    assert snapshot.available == {
        "structure", "traps", "bars", "spot_flow", "liq", "basis", "options", "health",
    }  # fmt: skip
    assert rig.spy.registry.skipped(snapshot.available) == ()
    assert rig.spy.errors == []
    assert set(rig.spy.calls) == set(RULE_IDS), "15 条规则都对着真实快照求值过"
    assert snapshot.expiry_stats_prev
    assert snapshot.liq
    assert isinstance(result.blocks["range"], RangeBlock)
    assert isinstance(result.blocks["pivots"], PivotsBlock)
    assert isinstance(result.blocks["sentinels"], SentinelsBlock)
    for block in result.blocks.values():  # 序列化再按契约读回，一字不差
        assert type(block).model_validate(block.model_dump(mode="json")) == block
    assert len(result.blocks["sentinels"].counts_24h) == 6


def test_rules_that_only_have_live_data_fire_through_the_real_engine(rig: Rig) -> None:
    """数据源健康与基差档位在回放里没有数据，只能在线上一轮里验证它们真的能出事件。"""
    first = END + 2 * MIN
    rig.pipeline.run(_inputs(first))
    second = first + MIN
    result = rig.pipeline.run(_inputs(second, alert="regular", down_since_ms=second - 9 * MIN))

    assert rig.spy.errors == []
    by_rule = {event.rule_id: event for event in result.new_events}
    assert {"basis_extreme", "data_health"} <= set(by_rule)
    assert by_rule["data_health"].severity == "info"
    assert "okx.rest" in by_rule["data_health"].title
    assert by_rule["basis_extreme"].cat == "derivatives"
    assert all(event.context for event in result.new_events)
    stored = {event.id for event in rig.store.sentinel_events(second, second + 1)}
    assert {event.id for event in result.new_events} <= stored
    block = result.blocks["sentinels"]
    assert isinstance(block, SentinelsBlock)
    assert {event.id for event in result.new_events} <= {event.id for event in block.events}

    again = rig.pipeline.run(_inputs(second + MIN, alert="regular", down_since_ms=second - 9 * MIN))
    assert not {e.rule_id for e in again.new_events} & {"basis_extreme", "data_health"}


def test_ladder_built_from_a_real_round_carries_p2_items_and_passes_the_contract(
    rig: Rig, rules: MarketRules
) -> None:
    result = rig.pipeline.run(_inputs(END + 10 * MIN))
    assert result.extras is not None
    price = price_at(MINUTES)
    block = build_ladder_block(
        price, None, None, None, rules.ladder, rules.rule_version, result.extras
    )
    assert LadderBlock.model_validate(block.model_dump(mode="json")) == block
    assert {c.id for c in block.categories} >= {"range", "div_trap", "pivot", "breakout"}
    past_cats = {item.cat for item in block.past}
    assert {"pivot", "breakout"} <= past_cats
    assert all(item.time_ms is not None and item.dir is not None for item in block.past)
    assert all(item.time_ms <= END + 10 * MIN for item in block.past if item.time_ms)
    assert any(item.cat == "range" for item in block.upcoming)
    assert block.view_pct == rig.rules.ladder.view_pct
    assert block.rule_version == f"{rules.rule_version}+{rig.rules.rule_version}"


def test_states_written_by_a_real_round_load_back_equal(rig: Rig) -> None:
    rig.pipeline.run(_inputs(END + 20 * MIN))
    loaded = load_states(rig.store, rig.rules)
    assert loaded is not None
    live = rig.pipeline._states  # 只读：比对内存与库里的状态
    assert loaded == live
    assert loaded.box_4h.range.closed, "状态里要真有箱体历史，否则这条往返没测到东西"
    assert any(state.confirmed for state in loaded.zigzag)


def test_rebuild_marks_history_events_as_backfilled_and_pushes_none(rig: Rig) -> None:
    """从零重建产生的历史事件只落库、标成 backfilled，不交给推送。"""
    assert rig.restored.mode == "fresh"
    assert rig.restored.events == ()
    stored = rig.store.sentinel_events(0, END + 1)
    assert stored
    flagged = rig.store.backfilled_event_ids([event.id for event in stored])
    assert set(flagged) == {event.id for event in stored if event.ts_ms <= END}


def test_sleeping_does_not_look_like_an_outage_of_every_source(rig: Rig) -> None:
    """合盖期间每次短暂唤醒都会跑一轮：网络没通、最近一次成功在睡前，不算数据源中断。

    醒来之后真的一直取不到，从恢复的那一轮起满触发线再报，只报一次。
    """
    asleep_ms = END + 60 * MIN
    down = SourceHealth("deribit.rest", ok=False, last_ok_ms=asleep_ms)
    rig.pipeline.run(P2Inputs(asleep_ms, price_at(MINUTES), health=(replace(down, ok=True),)))
    naps = [asleep_ms + gap * MIN for gap in (6, 21, 103)]
    woke = asleep_ms + 144 * MIN
    reported = {}
    for now_ms in (*naps, *(woke + n * MIN for n in range(10))):
        result = rig.pipeline.run(P2Inputs(now_ms, price_at(MINUTES), health=(down,)))
        assert result.failed == ()
        for event in result.new_events:
            if event.rule_id == "data_health":
                reported[now_ms] = event.lines[0]
    assert list(reported) == [woke + 6 * MIN]
    assert "已 6 分钟没有成功响应" in reported[woke + 6 * MIN]


def _outages(rig: Rig, now_ms: int, down: SourceHealth) -> list[str]:
    """跑一轮，返回这一轮报出的数据源中断。"""
    result = rig.pipeline.run(P2Inputs(now_ms, price_at(MINUTES), health=(down,)))
    assert result.failed == ()
    return [event.lines[0] for event in result.new_events if event.rule_id == "data_health"]


def test_a_clock_set_back_does_not_hide_an_outage(rig: Rig) -> None:
    """钟快了 6 小时又校正回来：旧读数落在未来，照用就要 6 小时后才报得出来。"""
    base_ms = END + 300 * MIN
    down = SourceHealth("bybit.rest", ok=False, last_ok_ms=base_ms + 6 * HOUR)
    assert _outages(rig, base_ms + 6 * HOUR, down) == []
    reported = {n: said for n in range(1, 12) if (said := _outages(rig, base_ms + n * MIN, down))}
    assert list(reported) == [7]
    assert "已 6 分钟没有成功响应" in reported[7][0]


def test_a_round_that_fails_to_read_still_counts_as_being_awake(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """醒来第一轮读库失败：中断仍从那一轮算起，不能推迟到读得出来的那一轮。"""
    asleep_ms = END + 700 * MIN
    down = SourceHealth("coinbase.rest", ok=False, last_ok_ms=asleep_ms)
    assert _outages(rig, asleep_ms, replace(down, ok=True)) == []
    woke = asleep_ms + 60 * MIN

    def locked(*args: Any) -> Any:
        raise StorageError("库被锁住了")

    with monkeypatch.context() as patch:
        patch.setattr(LiveFrames, "frame", locked)
        for n in range(3):
            with pytest.raises(StorageError):
                rig.pipeline.run(P2Inputs(woke + n * MIN, price_at(MINUTES), health=(down,)))
    reported = {n: said for n in range(3, 12) if (said := _outages(rig, woke + n * MIN, down))}
    assert list(reported) == [6]
    assert "已 6 分钟没有成功响应" in reported[6][0]
