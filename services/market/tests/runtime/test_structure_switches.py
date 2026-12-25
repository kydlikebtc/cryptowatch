"""结构口径开关接到运行时之后：旧破位随 range 块发布、换开关后旧状态作废并自动从零重建。"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterator
from typing import Any

import pytest

from contract import RangeBlock
from market.domain import Bar1m
from market.rules.structure_model import StructureRules
from market.runtime.p2.bootstrap import Bootstrap, Restored
from market.runtime.p2.calcs import default_calcs
from market.runtime.p2.events import MemoryEventLog
from market.runtime.p2.history import HistoryParams, load_history
from market.runtime.p2.runner import Runner, step_times, walk
from market.runtime.p2.states import init_states, load_states, save_meta, save_states
from market.runtime.p2.step import Stepper
from market.runtime.tuning import Tuning
from market.sentinel.types import EngineCfg
from market.storage.repo import MarketRepo, open_repo

MIN = 60_000
HOUR = 60 * MIN
T0 = 1_797_120_000_000  # 2026-12-13 00:00 UTC：整 4H / 1H 边界
MINUTES = 8 * 1440
END = T0 + MINUTES * MIN
HISTORY = HistoryParams(end_ms=END + 1, price_fresh_ms=5 * MIN, dvol_stale_ms=HOUR)
_LEVELS = (97_000.0, 100_200.0, 98_400.0, 94_800.0, 97_600.0, 101_000.0)
_STAY_MIN, _RAMP_MIN = 1_800, 360  # 每个平台停 30 小时，再用 6 小时走到下一个


def _price(minute: int) -> float:
    """平台之间来回走：走开时破位，停下来又成新箱体，两者相隔不到 48 小时。"""
    index, offset = divmod(minute, _STAY_MIN + _RAMP_MIN)
    here, there = _LEVELS[index % len(_LEVELS)], _LEVELS[(index + 1) % len(_LEVELS)]
    level = here + (there - here) * max(0, offset - _STAY_MIN) / _RAMP_MIN
    return level + 320 * math.sin(minute / 95) + 140 * math.sin(minute / 23)


def _bar(minute: int) -> Bar1m:
    opened, closed = _price(minute), _price(minute + 1)
    buy = 12.0 if closed >= opened else 8.0
    return Bar1m(
        "binance", "perp", "BTC", T0 + minute * MIN, opened, max(opened, closed) + 4,
        min(opened, closed) - 4, closed, 20.0, buy, 20.0 - buy,
    )  # fmt: skip


@pytest.fixture(scope="module")
def seeded() -> Iterator[MarketRepo]:
    store = open_repo("sqlite://")
    store.upsert_bars_1m([_bar(minute) for minute in range(MINUTES)])
    yield store
    store.close()


def _switched(rules: StructureRules, change: Callable[[dict[str, Any]], object]) -> StructureRules:
    raw = rules.model_dump()
    change(raw)
    return StructureRules.model_validate(raw)


def _keep(raw: dict[str, Any]) -> None:
    raw["breakout"]["track_with_new_box"] = True


SWITCHES: dict[str, Callable[[dict[str, Any]], object]] = {
    "new_box": _keep,
    "next_bar": lambda raw: raw["breakout"].update(count_from_next_bar=True),
    "drift": lambda raw: raw["range"]["timeframes"]["4h"].update(max_drift_ratio=0.6),
    "gap": lambda raw: raw["divergence"].update(min_gap_bars=4),
}


# ---------------------------------------------------------------- 发布的块
def _blocks(repo: MarketRepo, rules: StructureRules) -> list[RangeBlock]:
    """逐小时推进真实计算器，收下每一步要发布的 range 块。"""
    calcs = default_calcs()
    history = load_history(repo, rules, "BTC", HISTORY)
    stepper, states = Stepper(calcs, rules), init_states(calcs, rules)
    blocks = []
    for now_ms in range(T0 + HOUR, END + 1, HOUR):
        states, out = stepper.step(states, history.frame(now_ms), isolate=False)
        block = out.range_block(rules.rule_version)
        assert block is not None
        blocks.append(block)
    return blocks


def test_the_old_break_is_published_beside_the_new_box_only_with_the_switch(
    seeded: MarketRepo, structure_rules: StructureRules
) -> None:
    off = _blocks(seeded, structure_rules)
    on = _blocks(seeded, _switched(structure_rules, _keep))
    assert all(info.prior_breakout is None for b in off for info in (b.range_4h, b.range_1h))

    shown = [info for b in on for info in (b.range_4h, b.range_1h) if info.prior_breakout]
    assert shown
    assert all(info.in_range and info.breakout is None for info in shown)
    for plain, kept in zip(off, on, strict=True):  # 除了多出来的旧破位，其余一个字段也没变
        assert RangeBlock.model_validate(kept.model_dump()) == kept  # 过契约的全部校验
        stripped = {
            name: getattr(kept, name).model_copy(update={"prior_breakout": None})
            for name in ("range_4h", "range_1h")
        }
        same = kept.model_copy(update={**stripped, "rule_version": plain.rule_version})
        assert same == plain


# ---------------------------------------------------------------- 换开关 = 换版本 = 从零重建
def _restore(repo: MarketRepo, rules: StructureRules, cfg: EngineCfg, now_ms: int) -> Restored:
    runner = Runner(default_calcs(), rules, cfg, "BTC")
    restored = Bootstrap(runner, repo, Tuning()).restore(now_ms)
    assert restored is not None
    return restored


@pytest.mark.parametrize("name", SWITCHES)
def test_flipping_a_switch_rebuilds_from_scratch_at_the_next_start(
    structure_rules: StructureRules, sentinel_cfg: EngineCfg, name: str
) -> None:
    repo = open_repo("sqlite://")
    repo.upsert_bars_1m([_bar(minute) for minute in range(3 * 1440)])
    end = T0 + 3 * 24 * HOUR
    first = _restore(repo, structure_rules, sentinel_cfg, end)
    version = structure_rules.rule_version
    save_states(repo, first.states, None, version, end)
    save_meta(repo, first.meta, version, end)
    assert _restore(repo, structure_rules, sentinel_cfg, end).mode != "fresh"  # 没换口径：接着用

    changed = _switched(structure_rules, SWITCHES[name])
    again = _restore(repo, changed, sentinel_cfg, end)
    assert again.mode == "fresh"
    assert load_states(repo, structure_rules) is None  # 旧口径的状态已整表清掉
    repo.close()


def test_states_saved_before_the_break_bar_was_recorded_are_rebuilt(
    structure_rules: StructureRules, sentinel_cfg: EngineCfg, monkeypatch: pytest.MonkeyPatch
) -> None:
    """修订 r4 的状态里没有「破位那根越过了 TP1」：接着用会把它读成「没越过」，所以必须重建。"""
    repo = open_repo("sqlite://")
    repo.upsert_bars_1m([_bar(minute) for minute in range(3 * 1440)])
    end, version = T0 + 3 * 24 * HOUR, structure_rules.rule_version
    first = _restore(repo, structure_rules, sentinel_cfg, end)
    with monkeypatch.context() as older:
        older.setattr("market.runtime.p2.states.CALC_REVISION", "r4")
        save_states(repo, first.states, None, version, end)
        save_meta(repo, first.meta, version, end)
        assert load_states(repo, structure_rules) is not None  # 那时的程序读得出来
    assert _restore(repo, structure_rules, sentinel_cfg, end).mode == "fresh"
    repo.close()


def test_events_from_the_two_settings_share_dedup_keys(
    seeded: MarketRepo, structure_rules: StructureRules, sentinel_cfg: EngineCfg
) -> None:
    """换口径重建后，同一次破位的事件键不变：不会因为换了规则版本就把旧事重报一遍。"""

    def keys(rules: StructureRules) -> set[str]:
        calcs, log = default_calcs(), MemoryEventLog()
        runner = Runner(calcs, rules, sentinel_cfg, "BTC")
        history = load_history(seeded, rules, "BTC", HISTORY)
        times = step_times(T0 + HOUR, END, HOUR)
        for _ in walk(runner, history, init_states(calcs, rules), times, log, isolate=False):
            pass
        return {e.dedup_key for e in log.events if e.rule_id == "box_breakout"}

    off = keys(structure_rules)
    assert off
    assert keys(_switched(structure_rules, _keep)) == off
