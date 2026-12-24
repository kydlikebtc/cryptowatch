"""仓储层进出的不可变记录类型（与 ORM 行对象隔离，业务代码只见这些）。"""

from __future__ import annotations

from collections.abc import Mapping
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
class Benchmark:
    """一个归因窗口的同期基准（百分数）；取不到的那一项为 None，不写 0。"""

    btc_ret_pct: float | None = None
    peers_ret_pct: float | None = None
    peers_n: int | None = None
    """等权收益由多少个合约平均而来。"""


NO_BENCHMARK = Benchmark()


@dataclass(frozen=True, slots=True)
class OutcomeValues:
    """一个窗口的归因结果（做多视角，百分数）。"""

    ret_pct: float
    mfe_pct: float
    mae_pct: float
    filled_ms: int
    benchmark: Benchmark = NO_BENCHMARK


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


@dataclass(frozen=True, slots=True)
class RoundPrices:
    """某所一轮里全市场的最新价。"""

    exchange: Exchange
    at_ms: int
    prices: Mapping[str, float]
    """合约标识 → 最新价。"""
    scanned: tuple[str, ...]
    """这一轮评过分的合约；深扫失败的那轮为空。"""


@dataclass(frozen=True, slots=True)
class ScoreInputs:
    """某所一轮的打分输入；`payload` 的格式见 `squeeze.inputs`。"""

    exchange: Exchange
    at_ms: int
    rule_version: str
    contracts: int
    payload: bytes


@dataclass(frozen=True, slots=True)
class BenchmarkGap:
    """一条已回填、但还缺同期基准的归因。"""

    signal_id: int
    exchange: Exchange
    triggered_ms: int
    window_h: int
    known: Benchmark
    """已有的部分；补算只填空着的。"""


@dataclass(frozen=True, slots=True)
class ArchiveReport:
    """一次留存清理删掉的行数。"""

    inputs: int = 0
    prices: int = 0
