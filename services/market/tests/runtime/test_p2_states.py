"""计算器状态的落库与恢复：往返逐字节相同、全有或全无、只写变化的。"""

from __future__ import annotations

from dataclasses import replace

import pytest

from market.calc.state_codec import dump_state, state_key
from market.calc.states import RangeState, WaveState, ZigzagState
from market.domain_p2 import CalcStateRecord
from market.rules.structure_model import StructureRules
from market.runtime.p2.frames import Frame
from market.runtime.p2.history import HistoryParams, load_history
from market.runtime.p2.states import (
    CALC_REVISION,
    META_KEY,
    Meta,
    P2States,
    init_states,
    load_meta,
    load_states,
    save_meta,
    save_states,
)
from market.runtime.p2.step import Stepper
from market.storage.repo import MarketRepo

from .p2_fakes import HOUR, MIN, T0, FakeCalcs, seed_bars

MINUTES = 1440


def _stamped(version: str) -> str:
    """落库的版本戳：规则版本 + 计算口径修订号。"""
    return f"{version}#{CALC_REVISION}"


END = T0 + MINUTES * MIN


def _frame(repo: MarketRepo, rules: StructureRules, t_ms: int) -> Frame:
    params = HistoryParams(end_ms=END + 1, price_fresh_ms=5 * MIN, dvol_stale_ms=HOUR)
    return load_history(repo, rules, "BTC", params).frame(t_ms)


@pytest.fixture
def advanced(repo: MarketRepo, structure_rules: StructureRules, fake: FakeCalcs) -> P2States:
    """走过一天数据之后的状态（各计算器都已有内容）。"""
    seed_bars(repo, MINUTES, spike_at=range(600, 660))
    stepper = Stepper(fake.calcs(), structure_rules)
    states = init_states(fake.calcs(), structure_rules)
    states, _ = stepper.step(states, _frame(repo, structure_rules, END), isolate=False)
    return states


def test_states_round_trip_through_the_store(
    repo: MarketRepo, structure_rules: StructureRules, advanced: P2States
) -> None:
    version = structure_rules.rule_version
    assert advanced.cursor_ms == END - 4 * HOUR
    assert advanced.box_4h.range.closed or advanced.box_4h.range.active
    assert advanced.divergence.open  # 放量那一小时出了背离
    assert load_states(repo, structure_rules) is None  # 空库：没有可恢复的

    expected = 9 + len(structure_rules.traps.venues)
    assert save_states(repo, advanced, None, version, END) == len(advanced.records()) == expected
    restored = load_states(repo, structure_rules)
    assert restored == advanced
    assert [dump_state(s) for _, s, _ in restored.records()] == [
        dump_state(s) for _, s, _ in advanced.records()
    ]
    keys = [key for key, _, _ in advanced.records()]
    assert keys == [
        "range:4h", "breakout:4h", "wave", "range:1h", "breakout:1h",
        "zigzag:small", "zigzag:mid", "zigzag:large", "divergence",
        *(f"traps:{venue}" for venue in structure_rules.traps.venues),
    ]  # fmt: skip
    record = repo.load_calc_state("range:4h")
    assert record is not None
    assert (record.rule_version, record.cursor_ms, record.saved_ms) == (
        _stamped(version),
        END - 4 * HOUR,
        END,
    )


def test_only_changed_states_are_written(
    repo: MarketRepo, structure_rules: StructureRules, advanced: P2States
) -> None:
    version = structure_rules.rule_version
    save_states(repo, advanced, None, version, END)
    assert save_states(repo, advanced, advanced, version, END + MIN) == 0
    moved = replace(advanced, divergence=replace(advanced.divergence, cursor_ms=END))
    assert save_states(repo, moved, advanced, version, END + 2 * MIN) == 1
    saved = repo.load_calc_state("divergence")
    assert saved is not None
    assert (saved.cursor_ms, saved.saved_ms) == (END, END + 2 * MIN)
    untouched = repo.load_calc_state("wave")
    assert untouched is not None
    assert untouched.saved_ms == END


@pytest.mark.parametrize(
    "problem", ["missing", "version", "revision", "old_oi_basis", "garbage", "shape", "cursor"]
)
def test_unusable_states_are_discarded_as_a_whole(
    repo: MarketRepo, structure_rules: StructureRules, advanced: P2States, problem: str
) -> None:
    version, stamp = structure_rules.rule_version, _stamped(structure_rules.rule_version)
    save_states(repo, advanced, None, version, END)
    save_meta(repo, Meta(T0, END), version, END)
    wave_key, zigzag_key = state_key(WaveState), state_key(ZigzagState, "mid")
    if problem == "missing":
        repo.delete_calc_states()  # 重写一遍，但少最后一份（某个场所的套单状态）
        for key, state, cursor in advanced.records()[:-1]:
            repo.save_calc_state(CalcStateRecord(key, stamp, cursor, dump_state(state), END))
    elif problem == "version":
        repo.save_calc_state(CalcStateRecord(zigzag_key, "旧版本", 0, "{}", END))
    elif problem == "revision":  # 规则版本没变、计算口径修订过：旧状态同样不能接着用
        state = advanced.records()[0][1]
        repo.save_calc_state(CalcStateRecord(zigzag_key, version, 0, dump_state(state), END))
    elif problem == "old_oi_basis":  # r2 的套单状态是按双边 OI 算的：整体重建，不能接着用
        assert stamp != f"{version}#r2"
        for key, state, cursor in advanced.records():
            old = CalcStateRecord(key, f"{version}#r2", cursor, dump_state(state), END)
            repo.save_calc_state(old)
    elif problem == "garbage":
        repo.save_calc_state(CalcStateRecord(zigzag_key, stamp, 0, "不是 JSON", END))
    elif problem == "shape":
        repo.save_calc_state(CalcStateRecord(zigzag_key, stamp, 0, '{"level":"mid"}', END))
    else:  # 波段比箱体多走了一根：三者不同步，不能带病恢复
        drifted = replace(advanced.box_4h.wave or WaveState(0), cursor_ms=END)
        repo.save_calc_state(CalcStateRecord(wave_key, stamp, END, dump_state(drifted), END))

    assert load_states(repo, structure_rules) is None
    assert repo.load_calc_state(state_key(RangeState, "4h")) is None  # 整表清空，连来历一起
    assert repo.load_calc_state(META_KEY) is None


def test_meta_round_trip_and_tolerates_bad_rows(
    repo: MarketRepo, structure_rules: StructureRules
) -> None:
    version = structure_rules.rule_version
    assert load_meta(repo, version) is None
    save_meta(repo, Meta(history_from_ms=T0, stepped_ms=END), version, END)
    assert load_meta(repo, version) == Meta(T0, END)
    assert load_meta(repo, "别的版本") is None
    stamp = _stamped(version)
    repo.save_calc_state(CalcStateRecord(META_KEY, stamp, 0, '{"history_from_ms": 1}', END))
    assert load_meta(repo, version) is None
    repo.save_calc_state(CalcStateRecord(META_KEY, stamp, 0, "坏的", END))
    assert load_meta(repo, version) is None
    repo.save_calc_state(  # 计算口径修订之前写下的来历：不认
        CalcStateRecord(META_KEY, version, END, '{"history_from_ms": 1, "stepped_ms": 2}', END)
    )
    assert load_meta(repo, version) is None


def test_meta_round_trips_with_and_without_the_bar_count(repo: MarketRepo) -> None:
    """评审 L-06：来历里多了「游标之前有多少根 1m 条」；老记录没有这两项，读出来是 None。"""
    version = "structure-rules-v1"
    full = Meta(history_from_ms=T0, stepped_ms=END, audit_to_ms=END - 60_000, audit_bars=1234)
    save_meta(repo, full, version, END)
    assert load_meta(repo, version) == full
    save_meta(repo, Meta(T0, END), version, END)
    assert load_meta(repo, version) == Meta(T0, END, None, None)
