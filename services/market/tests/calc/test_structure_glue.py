"""structure.advance：逐根驱动 range → breakout → wave，中间各根只看得到截至那一根的数据。

三个计算器在地基阶段还是桩，这里用记录调用的替身验证驱动顺序与传参（实现后另有端到端测试）。
"""

from __future__ import annotations

import dataclasses
from collections.abc import Sequence
from typing import Any

import pytest

from contract import RangeTimeframe
from contract.samples import build_range_block
from market.calc import breakout as breakout_calc
from market.calc import range as range_calc
from market.calc import wave as wave_calc
from market.calc.states import NO_CURSOR, AtrState, BreakoutState, RangeState, WaveState
from market.calc.structure import BoxCtx, BoxStates, advance, init_states
from market.domain_p2 import BarAgg
from market.rules.p2 import load_structure_rules

from .p2_factories import bar

RULES = load_structure_rules()
SAMPLE = build_range_block()
RANGE_INFO = SAMPLE.range_1h.model_copy(update={"breakout": None})
BREAKOUT = SAMPLE.range_1h.breakout


class Calls:
    """把三个计算器换成替身：只推进 cursor，并记下每次调用看到的东西。"""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.log: list[tuple[str, int, int, float | None]] = []
        self.wave_ctx: list[Any] = []
        monkeypatch.setattr(range_calc, "step", self.range_step)
        monkeypatch.setattr(breakout_calc, "step", self.breakout_step)
        monkeypatch.setattr(wave_calc, "step", self.wave_step)

    def range_step(self, state: RangeState, bars: Sequence[BarAgg], ctx: Any, rules: Any) -> Any:
        self.log.append(("range", len(bars), ctx.now_ms, ctx.price))
        cursor = bars[-1].open_ms if bars else state.cursor_ms
        return dataclasses.replace(state, cursor_ms=cursor), RANGE_INFO

    def breakout_step(
        self, state: BreakoutState, bars: Sequence[BarAgg], ctx: Any, rules: Any
    ) -> Any:
        assert ctx.range_state.cursor_ms == (bars[-1].open_ms if bars else NO_CURSOR)
        self.log.append(("breakout", len(bars), ctx.now_ms, None))
        return dataclasses.replace(state, cursor_ms=ctx.range_state.cursor_ms), BREAKOUT

    def wave_step(self, state: WaveState, bars: Sequence[BarAgg], ctx: Any, rules: Any) -> Any:
        self.log.append(("wave", len(bars), ctx.now_ms, None))
        self.wave_ctx.append(ctx)
        return dataclasses.replace(state, cursor_ms=ctx.range_state.cursor_ms), SAMPLE.wave


def _states(with_wave: bool) -> BoxStates:
    tf: RangeTimeframe = "4h" if with_wave else "1h"
    return BoxStates(
        RangeState(tf, NO_CURSOR, AtrState(14)),
        BreakoutState(tf, NO_CURSOR),
        WaveState(NO_CURSOR) if with_wave else None,
    )


def test_catch_up_feeds_one_bar_at_a_time_without_lookahead(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = Calls(monkeypatch)
    bars = [bar(i, 100.0 + i, "1h") for i in range(3)]
    now = bars[-1].close_ms + 90_000
    states, out = advance(_states(False), bars, BoxCtx(now, 123.0), RULES)
    # 中间各根：只看到截至那根的前缀，时刻 / 现价取那根的收盘；最后一根才用调用方给的时刻与现价
    assert calls.log == [
        ("range", 1, bars[0].close_ms, 100.0), ("breakout", 1, bars[0].close_ms, None),
        ("range", 2, bars[1].close_ms, 101.0), ("breakout", 2, bars[1].close_ms, None),
        ("range", 3, now, 123.0), ("breakout", 3, now, None),
    ]  # fmt: skip
    assert states.range.cursor_ms == states.breakout.cursor_ms == bars[-1].open_ms
    assert states.wave is None
    assert out.wave is None
    assert out.range_info.breakout == BREAKOUT


def test_4h_also_drives_wave_with_upstream_states(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = Calls(monkeypatch)
    bars = [bar(i) for i in range(2)]
    boosters = SAMPLE.wave.boosters
    states, out = advance(_states(True), bars, BoxCtx(bars[-1].close_ms, 99.0, boosters), RULES)
    assert [name for name, *_ in calls.log] == ["range", "breakout", "wave"] * 2
    last = calls.wave_ctx[-1]
    assert last.range_state == states.range
    assert last.breakout_state == states.breakout
    assert last.breakout == BREAKOUT
    assert last.boosters == boosters
    assert states.wave is not None
    assert states.wave.cursor_ms == bars[-1].open_ms
    assert out.wave == SAMPLE.wave


def test_only_new_bars_are_replayed_and_no_new_bar_just_refreshes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = Calls(monkeypatch)
    bars = [bar(i, timeframe="1h") for i in range(4)]
    start = dataclasses.replace(
        _states(False),
        range=RangeState("1h", bars[1].open_ms, AtrState(14)),
        breakout=BreakoutState("1h", bars[1].open_ms),
    )
    states, _ = advance(start, bars, BoxCtx(bars[-1].close_ms, 1.0), RULES)
    assert [(name, n) for name, n, *_ in calls.log if name == "range"] == [
        ("range", 3),
        ("range", 4),
    ]
    calls.log.clear()
    again, _ = advance(states, bars, BoxCtx(bars[-1].close_ms + 5, 2.0), RULES)
    assert again == states
    assert calls.log == [
        ("range", 4, bars[-1].close_ms + 5, 2.0), ("breakout", 4, bars[-1].close_ms + 5, None),
    ]  # fmt: skip


def test_input_states_are_not_mutated(monkeypatch: pytest.MonkeyPatch) -> None:
    Calls(monkeypatch)
    start = _states(True)
    advance(start, [bar(0), bar(1)], BoxCtx(1, None), RULES)
    assert start == _states(True)


def test_init_states_delegates_to_calculators(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(range_calc, "init_state", lambda tf, rules: ("range", tf))
    monkeypatch.setattr(breakout_calc, "init_state", lambda tf: ("breakout", tf))
    monkeypatch.setattr(wave_calc, "init_state", lambda: "wave")
    assert init_states("4h", RULES) == BoxStates(("range", "4h"), ("breakout", "4h"), "wave")  # type: ignore[arg-type]
    assert init_states("1h", RULES) == BoxStates(("range", "1h"), ("breakout", "1h"), None)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="只跑 4h / 1h"):
        init_states("1d", RULES)
