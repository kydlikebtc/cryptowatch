"""仓储层进出的不可变记录类型（与 ORM 行对象隔离，业务代码只见这些）。"""

from __future__ import annotations

from dataclasses import dataclass

from contract import Exchange, StageCode

SignalKey = tuple[str, str, str]
"""信号去重键：(exchange, inst_id, stage_code)。"""
ContractKey = tuple[str, str]
"""合约键：(exchange, inst_id)。"""


@dataclass(frozen=True, slots=True)
class RunRecord:
    """一轮扫描的记录。"""

    started_ms: int
    finished_ms: int
    rule_version: str
    universe_binance: int
    universe_okx: int
    deep_binance: int
    deep_okx: int
    errors: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class SignalDraft:
    """待写入的信号；`snapshot_json` 是触发时刻冻结的候选快照。"""

    exchange: Exchange
    sym: str
    inst_id: str
    stage_code: StageCode
    score: int
    price: float
    triggered_ms: int
    snapshot_json: str
    prev_stage_code: StageCode | None = None
    """由哪个阶段进入；首次见到该合约为 None。"""

    @property
    def key(self) -> SignalKey:
        return (self.exchange, self.inst_id, self.stage_code)


@dataclass(frozen=True, slots=True)
class StageSpell:
    """一个合约最近一次连续停留的阶段。"""

    exchange: Exchange
    inst_id: str
    stage_code: StageCode
    entered_ms: int | None
    """进入该阶段的时刻；None 表示不明（第一次见到时它已经在里面了）。"""
    last_seen_ms: int
    """最近一次评出这个阶段的轮次时刻。"""

    @property
    def key(self) -> ContractKey:
        return (self.exchange, self.inst_id)


@dataclass(frozen=True, slots=True)
class OutcomeValues:
    """一个窗口的归因结果（做多视角，百分数）。"""

    ret_pct: float
    mfe_pct: float
    mae_pct: float
    filled_ms: int


@dataclass(frozen=True, slots=True)
class StoredSignal:
    """库里的一条信号及其已回填的窗口（按窗口小时数升序）。"""

    id: int
    exchange: Exchange
    sym: str
    inst_id: str
    stage_code: StageCode
    score: int
    price: float
    triggered_ms: int
    outcomes: tuple[tuple[int, OutcomeValues], ...] = ()
    prev_stage_code: StageCode | None = None

    def outcome(self, window_h: int) -> OutcomeValues | None:
        """指定窗口的结果；未回填为 None。"""
        return next((v for w, v in self.outcomes if w == window_h), None)


@dataclass(frozen=True, slots=True)
class PruneReport:
    """一次保留期清理删掉的行数。"""

    runs: int = 0
    signals: int = 0
    outcomes: int = 0
    give_ups: int = 0
    spells: int = 0

    @property
    def total(self) -> int:
        return self.runs + self.signals + self.outcomes + self.give_ups + self.spells
