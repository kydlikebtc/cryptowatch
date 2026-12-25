"""P2 全部计算器状态的打包、落库与恢复。

恢复是「全有或全无」：任何一份缺失、规则版本不符、解码失败、或同一周期的箱体 / 破位 / 波段游标
不一致，就整体丢弃并从零重建——箱体、破位、波段三者互相依赖，带着一半旧状态继续算会悄悄算错。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Final

from common.logging import get_logger
from contract import PIVOT_LEVELS
from market.calc.state_codec import dump_state, load_state, state_key
from market.calc.states import (
    BreakoutState,
    DivergenceState,
    RangeState,
    TrapState,
    WaveState,
    ZigzagState,
)
from market.calc.structure import BoxStates
from market.domain_p2 import CalcStateRecord
from market.ports import Store
from market.rules.structure_model import StructureRules
from market.runtime.p2.calcs import Calcs

__all__ = [
    "CALC_REVISION",
    "META_KEY",
    "Meta",
    "P2States",
    "init_states",
    "load_meta",
    "load_states",
    "meta_record",
    "save_meta",
    "save_states",
    "state_records",
]

_log = get_logger(__name__)

META_KEY = "runtime:meta"
"""运行时自己的记录（不是计算器状态）：状态是从哪一刻的历史开始算出来的。"""

CALC_REVISION: Final = "r6"
"""计算口径的修订号，和规则版本一起盖在每份落库的状态上。

规则文件没变、但计算器的算法或输入口径变了时递增：库里旧修订的状态与新口径对不上，读出来按
「版本不符」处理，自动从零重建一次。
- r2：ZigZag 换腿时新腿候选的取法（评审 L-01 / L-02）。
- r3：OI 统一成单边口径。Bybit 套单状态里记着双边口径的 OI 增量与分位阈值，与迁移后减半的
  OI 历史（`storage.migrate` 版本 3）对不上。
- r4：未平仓量有了历史回补。套单只在 4H 收盘那一步看 OI，之前因为缺 OI 而跳过的 K 线不会再看，
  要用补好的历史从零认一遍。
- r5：破位跟踪多记了「破位那根自己就越过了 TP1」（`BreakoutTrack.tp1_on_break_bar`）。旧状态里没有
  这一项，补不出来：之后的 K 线已经改写了延伸幅度，看不出破位那根走到过哪里。
- r6：套单容得下改变不了方向的买卖量缺口（`calc.traps`）。之前因为缺一两分钟而跳过的 4H 不会再看，
  要用历史从零认一遍。

口径开关（`rules.structure_model`）不用动这里：它们会改规则版本，效果相同。
"""


def _stamp(version: str) -> str:
    """落库用的版本戳：规则版本 + 计算修订号。"""
    return f"{version}#{CALC_REVISION}"


@dataclass(frozen=True, slots=True)
class P2States:
    """一个时刻的全部计算器状态。

    Attributes:
        box_4h / box_1h: 箱体、破位（4H 另带波段）。
        zigzag: 各级拐点状态，顺序同 `contract.PIVOT_LEVELS`（small / mid / large）。
        divergence: CVD 背离。
        traps: 各场所套单状态，顺序同规则 `traps.venues`。
    """

    box_4h: BoxStates
    box_1h: BoxStates
    zigzag: tuple[ZigzagState, ...]
    divergence: DivergenceState
    traps: tuple[TrapState, ...]

    @property
    def cursor_ms(self) -> int:
        """4H 箱体处理到的最后一根 K 线的开盘时刻（日志与「落后多久」的判断用）。"""
        return self.box_4h.range.cursor_ms

    def records(self) -> tuple[tuple[str, object, int], ...]:
        """`(落库键, 状态, cursor_ms)`，顺序稳定。"""
        out: list[tuple[str, object, int]] = []
        for timeframe, box in (("4h", self.box_4h), ("1h", self.box_1h)):
            out.append((state_key(RangeState, timeframe), box.range, box.range.cursor_ms))
            out.append((state_key(BreakoutState, timeframe), box.breakout, box.breakout.cursor_ms))
            if box.wave is not None:
                out.append((state_key(WaveState), box.wave, box.wave.cursor_ms))
        out.extend((state_key(ZigzagState, z.level), z, z.cursor_ms) for z in self.zigzag)
        out.append((state_key(DivergenceState), self.divergence, self.divergence.cursor_ms))
        out.extend((state_key(TrapState, t.venue), t, t.cursor_ms) for t in self.traps)
        return tuple(out)


@dataclass(frozen=True, slots=True)
class Meta:
    """状态的来历。

    Attributes:
        history_from_ms: 重建时主序列最早一根 1m 条的开盘时刻。之后回补又往前填了更早的历史，
            就该从零重建一次（箱体、拐点的历史样本会变多）。
        stepped_ms: 状态最近一次被推进到的时刻（重启后从这里接着逐步补算）。
        audit_to_ms / audit_bars: 点数的基准——主序列 `history_from_ms ≤ open_ms ≤ audit_to_ms`
            的 1m 条在状态处理到那里时共有 `audit_bars` 根。之后这一段的条数变多，说明回补在
            **游标之前**填进了当时缺的 K 线；计算器只处理游标之后的条，只能从零重建（评审 L-06）。
            老的记录没有这两项，为 None（由线上那一侧按当时的库补记）。
        oi_late: 状态走过之后才补到它本该用上的未平仓量，还欠一次从零重建。
    """

    history_from_ms: int
    stepped_ms: int
    audit_to_ms: int | None = None
    audit_bars: int | None = None
    oi_late: bool = False


def init_states(calcs: Calcs, rules: StructureRules) -> P2States:
    """全部计算器的空状态。"""
    return P2States(
        box_4h=calcs.init_box("4h", rules),
        box_1h=calcs.init_box("1h", rules),
        zigzag=tuple(calcs.init_zigzag(level, rules) for level in PIVOT_LEVELS),
        divergence=calcs.init_divergence(rules),
        traps=tuple(calcs.init_traps(venue) for venue in rules.traps.venues),
    )


def _load_one[T](store: Store, state_type: type[T], part: str | None, version: str) -> T:
    key = state_key(state_type, part)
    record = store.load_calc_state(key)
    if record is None:
        raise ValueError(f"缺少状态 {key}")
    if record.rule_version != _stamp(version):
        raise ValueError(
            f"状态 {key} 的版本是 {record.rule_version}，当前为 {_stamp(version)}"
            "（规则版本或计算修订号变了）"
        )
    return load_state(state_type, record.payload)


def _load_box(store: Store, timeframe: str, version: str, *, wave: bool) -> BoxStates:
    range_state = _load_one(store, RangeState, timeframe, version)
    breakout = _load_one(store, BreakoutState, timeframe, version)
    wave_state = _load_one(store, WaveState, None, version) if wave else None
    cursors = {range_state.cursor_ms, breakout.cursor_ms}
    if wave_state is not None:
        cursors.add(wave_state.cursor_ms)
    if len(cursors) > 1:
        raise ValueError(f"{timeframe} 的箱体 / 破位 / 波段游标不一致: {sorted(cursors)}")
    return BoxStates(range_state, breakout, wave_state)


def load_states(store: Store, rules: StructureRules) -> P2States | None:
    """从库里恢复全部状态；不完整或不可用时清空状态表并返回 None（调用方从零重建）。"""
    version = rules.rule_version
    try:
        states = P2States(
            box_4h=_load_box(store, "4h", version, wave=True),
            box_1h=_load_box(store, "1h", version, wave=False),
            zigzag=tuple(_load_one(store, ZigzagState, level, version) for level in PIVOT_LEVELS),
            divergence=_load_one(store, DivergenceState, None, version),
            traps=tuple(
                _load_one(store, TrapState, venue, version) for venue in rules.traps.venues
            ),
        )
    except ValueError as exc:
        deleted = store.delete_calc_states()
        if deleted:
            _log.warning(
                "p2_states_unusable", reason=str(exc), deleted=deleted, rule_version=version
            )
        else:  # 库里本来就没有状态（首次启动）：不是故障
            _log.info("p2_states_absent", rule_version=version)
        return None
    _log.info("p2_states_loaded", cursor_ms=states.cursor_ms, rule_version=version)
    return states


def state_records(
    states: P2States, previous: P2States | None, version: str, now_ms: int
) -> tuple[CalcStateRecord, ...]:
    """变化了的状态对应的库行。`previous` 为 None 时全部都要写。"""
    before = {} if previous is None else {key: state for key, state, _ in previous.records()}
    return tuple(
        CalcStateRecord(key, _stamp(version), cursor_ms, dump_state(state), now_ms)
        for key, state, cursor_ms in states.records()
        if key not in before or before[key] != state
    )


def save_states(
    store: Store, states: P2States, previous: P2States | None, version: str, now_ms: int
) -> int:
    """把变化了的状态写回库里，返回写入的份数。`previous` 为 None 时全部写入。"""
    records = state_records(states, previous, version, now_ms)
    store.save_calc_states(records)
    return len(records)


def load_meta(store: Store, version: str) -> Meta | None:
    """读取状态的来历；没有、版本（规则版本 + 计算修订号）不符或内容不合法为 None。"""
    record = store.load_calc_state(META_KEY)
    if record is None or record.rule_version != _stamp(version):
        return None
    try:
        data = json.loads(record.payload)
        audit_to, audit_bars = data.get("audit_to_ms"), data.get("audit_bars")
        return Meta(
            int(data["history_from_ms"]),
            int(data["stepped_ms"]),
            None if audit_to is None else int(audit_to),
            None if audit_bars is None else int(audit_bars),
            data.get("oi_late") is True,
        )
    except (ValueError, KeyError, TypeError, AttributeError):
        _log.warning("p2_meta_unreadable", payload=record.payload[:80])
        return None


def meta_record(meta: Meta, version: str, now_ms: int) -> CalcStateRecord:
    """状态的来历对应的库行。"""
    payload = json.dumps(
        {
            "history_from_ms": meta.history_from_ms,
            "stepped_ms": meta.stepped_ms,
            "audit_to_ms": meta.audit_to_ms,
            "audit_bars": meta.audit_bars,
            "oi_late": meta.oi_late,
        },
        sort_keys=True,
    )
    return CalcStateRecord(META_KEY, _stamp(version), meta.stepped_ms, payload, now_ms)


def save_meta(store: Store, meta: Meta, version: str, now_ms: int) -> None:
    """写入状态的来历。"""
    store.save_calc_state(meta_record(meta, version, now_ms))
