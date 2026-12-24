"""一轮计算：取数 → 调 `market.calc` 的纯函数 → 各块的 payload（P1 六个，接了 P2 再加三个）。

每个块各自隔离：某个计算器抛异常只少那一个块（记日志），不影响其余块；
超出本轮时间预算后不再开始计算新的块。本模块是同步的，由运行时丢到工作线程里执行。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final

from pydantic import BaseModel

from common.logging import get_logger
from contract import DerivativesBlock, LadderBlock, MarketBlock, OptionsBlock, StructureBlock
from contract.macro import MacroEvent
from market.calc.basis import basis_info
from market.calc.flow import flow_windows
from market.calc.funding import funding_rows
from market.calc.kpi import build_market_block
from market.calc.ladder import build_ladder_block
from market.calc.macro import build_macro_block
from market.calc.oi import oi_rows
from market.calc.options import build_options_block
from market.calc.spot import spot_rows
from market.calc.vp import build_structure_block
from market.domain import DvolPoint, LastPrice, SourceHealth
from market.runtime.inputs import Reader, flow_inputs
from market.runtime.p2.pipeline import (
    BLOCK_PIVOTS,
    BLOCK_RANGE,
    BLOCK_SENTINELS,
    P2Inputs,
    P2Result,
)

__all__ = ["BLOCK_ORDER", "P2_BLOCK_ORDER", "ComputeRequest", "ComputeResult", "compute_blocks"]

_log = get_logger(__name__)

BLOCK_ORDER: Final = ("options", "derivatives", "structure", "market", "ladder", "macro")
"""P1 六个块的计算顺序：market 要用 options 的 KPI，ladder 要用前三个块。"""
P2_BLOCK_ORDER: Final = (BLOCK_RANGE, BLOCK_PIVOTS, BLOCK_SENTINELS)
"""P2 的三个块：排在 market 之后（哨兵规则读前面的块）、ladder 之前（梯度图要用箱体与拐点）。"""
_LADDER_AT: Final = BLOCK_ORDER.index("ladder")
_FULL_ORDER: Final = (*BLOCK_ORDER[:_LADDER_AT], *P2_BLOCK_ORDER, *BLOCK_ORDER[_LADDER_AT:])
_OVER_BUDGET: Final = "超出本轮时间预算"


@dataclass(frozen=True, slots=True)
class ComputeRequest:
    """一轮计算的输入。

    Attributes:
        live_price: 实时价通道的最新价；没有为 None。
        health: 全部数据源的健康（进 market 块）。
        with_options / with_macro: 本轮是否到了期权 / 宏观块的周期。
        options_stale_ms: 期权链快照超过该时长就不出 options 块。
        last_options: 最近一次算出的 options 块（不到期权周期的轮次沿用它）。
        macro_error: 本轮宏观采集失败的原因；成功或未采集为 None。
        over_budget: 返回 True 表示本轮时间预算已用完。
        p2: 一轮 P2（`P2Pipeline.run`）；没接 P2 为 None。
        macro_events: 经济日历上的事件（P4 记着的，宏观哨兵用）；没有为 None。
    """

    live_price: LastPrice | None
    health: Sequence[SourceHealth]
    with_options: bool
    with_macro: bool
    options_stale_ms: int
    last_options: OptionsBlock | None
    macro_error: str | None
    over_budget: Callable[[], bool]
    p2: Callable[[P2Inputs], P2Result] | None = None
    macro_events: tuple[MacroEvent, ...] | None = None


@dataclass(frozen=True, slots=True)
class ComputeResult:
    """一轮计算的产出。

    Attributes:
        blocks: 块名 → payload，按 `BLOCK_ORDER`（P2 的块插在 ladder 之前，见 `P2_BLOCK_ORDER`）。
        failed: 计算器抛异常的块。
        skipped: 因时间预算或缺输入而没算的块 → 原因。
        options: 之后的轮次可沿用的 options 块（本轮算出的，或仍然有效的上一份）。
        p2: 本轮 P2 的产出（新事件等）；没接 P2、超预算或整体失败为 None。
    """

    blocks: Mapping[str, BaseModel]
    failed: tuple[str, ...]
    skipped: Mapping[str, str]
    options: OptionsBlock | None
    p2: P2Result | None = None


class _Run:
    def __init__(self, reader: Reader, request: ComputeRequest) -> None:
        self._reader = reader
        self._request = request
        self._blocks: dict[str, BaseModel] = {}
        self._failed: list[str] = []
        self._skipped: dict[str, str] = {}

    def _step[T: BaseModel](self, name: str, build: Callable[[], T | None]) -> T | None:
        """算一个块：超预算跳过，异常隔离；`build` 返回 None 表示缺输入（它自己登记原因）。"""
        if self._request.over_budget():
            self._skipped[name] = _OVER_BUDGET
            _log.warning("block_skipped_over_budget", block=name)
            return None
        try:
            payload = build()
        except Exception as exc:  # 单个计算器失败不许影响其余块
            _log.exception("block_failed", block=name, error=type(exc).__name__)
            self._failed.append(name)
            return None
        if payload is not None:
            self._blocks[name] = payload
        return payload

    def _options(self) -> OptionsBlock | None:
        reader = self._reader
        chain = reader.store.latest_option_chain(reader.symbol)
        if chain is None:
            self._skipped["options"] = "还没有期权链快照"
            return None
        age_ms = reader.now_ms - chain.ts_ms
        if age_ms > self._request.options_stale_ms:
            self._skipped["options"] = "期权链快照过旧"
            _log.warning("options_chain_stale", age_ms=age_ms)
            return None
        dvol = self._fresh_dvol()
        rules = reader.rules
        return build_options_block(chain, dvol, reader.now_ms, rules.options, rules.rule_version)

    def _fresh_dvol(self) -> DvolPoint | None:
        """最新的 DVOL 点；与期权链同一条时效线，过旧即为 None（输出 null，不拿旧值冒充）。"""
        reader = self._reader
        dvol = reader.store.latest_dvol(reader.symbol)
        if dvol is None:
            return None
        age_ms = reader.now_ms - dvol.ts_ms
        if age_ms > self._request.options_stale_ms:
            _log.warning("dvol_stale", age_ms=age_ms, stale_ms=self._request.options_stale_ms)
            return None
        return dvol

    def _derivatives(self, price: float | None) -> DerivativesBlock:
        reader, rules = self._reader, self._reader.rules
        now_ms, tolerance_ms = reader.now_ms, reader.tolerance_ms
        oi, spot = reader.oi(), reader.spot()
        return DerivativesBlock(
            funding=funding_rows(reader.funding(), now_ms, rules.funding),
            oi=oi_rows(oi, now_ms, rules.oi, tolerance_ms=tolerance_ms),
            spot=spot_rows(spot, now_ms, price, rules.spot),
            basis=basis_info(reader.basis(), now_ms, rules.basis),
            rule_version=rules.rule_version,
            flow_windows=flow_windows(
                flow_inputs(spot, oi), now_ms, rules.spot, tolerance_ms=tolerance_ms
            ),
        )

    def _price(self) -> float | None:
        try:
            return self._reader.price(self._request.live_price)
        except Exception:  # 读不到现价时各块照常计算，相关字段为 null
            _log.exception("price_read_failed")
            return None

    def _p2(
        self,
        price: float | None,
        market: MarketBlock | None,
        derivatives: DerivativesBlock | None,
        options: OptionsBlock | None,
    ) -> P2Result | None:
        """跑一轮 P2 并登记它的块；它内部各部分已各自隔离，这里兜住取数等整体失败。"""
        request = self._request
        if request.p2 is None:
            return None
        if request.over_budget():
            self._skipped.update(dict.fromkeys(P2_BLOCK_ORDER, _OVER_BUDGET))
            _log.warning("block_skipped_over_budget", block="p2")
            return None
        inputs = P2Inputs(
            now_ms=self._reader.now_ms,
            price=price,
            market=market,
            derivatives=derivatives,
            options=options,
            options_fresh=request.with_options and "options" in self._blocks,
            health=tuple(request.health),
            macro_events=request.macro_events,
        )
        try:
            result = request.p2(inputs)
        except Exception as exc:  # P2 整体失败不许影响 P1 的块
            _log.exception("block_failed", block="p2", error=type(exc).__name__)
            self._failed.extend(P2_BLOCK_ORDER)
            return None
        self._blocks.update(result.blocks)
        self._failed.extend(result.failed)
        self._skipped.update(result.skipped)
        return result

    def _ladder(
        self,
        price: float | None,
        structure: StructureBlock | None,
        options: OptionsBlock | None,
        derivatives: DerivativesBlock | None,
        p2: P2Result | None,
    ) -> LadderBlock:
        """梯度图；带 P2 条目的版本拼不出来时退回只含 P1 条目的版本（记日志）。"""
        rules, version = self._reader.rules.ladder, self._reader.rules.rule_version
        extras = None if p2 is None else p2.extras
        if extras is not None:
            try:
                return build_ladder_block(
                    price, structure, options, derivatives, rules, version, extras
                )
            except Exception as exc:
                _log.exception("ladder_p2_items_failed", error=type(exc).__name__)
        return build_ladder_block(price, structure, options, derivatives, rules, version)

    def run(self) -> ComputeResult:
        reader, request, rules = self._reader, self._request, self._reader.rules
        price = self._price()
        options = request.last_options
        if request.with_options:
            options = self._step("options", self._options)
        derivatives = self._step("derivatives", lambda: self._derivatives(price))
        structure: StructureBlock | None = self._step(
            "structure",
            lambda: build_structure_block(reader.structure(price), reader.now_ms, rules.vp),
        )
        market = self._step(
            "market",
            lambda: build_market_block(reader.market(price, options, request.health), rules),
        )
        p2 = self._p2(price, market, derivatives, options)
        self._step("ladder", lambda: self._ladder(price, structure, options, derivatives, p2))
        if request.with_macro:
            self._step(
                "macro", lambda: build_macro_block(reader.macro(request.macro_error), rules.macro)
            )
        ordered: dict[str, BaseModel] = {
            name: self._blocks[name] for name in _FULL_ORDER if name in self._blocks
        }
        return ComputeResult(
            blocks=MappingProxyType(ordered),
            failed=tuple(self._failed),
            skipped=MappingProxyType(dict(self._skipped)),
            options=options,
            p2=p2,
        )


def compute_blocks(reader: Reader, request: ComputeRequest) -> ComputeResult:
    """按 `BLOCK_ORDER` 计算本轮到期的块。不抛异常（取数失败也只算在对应块头上）。"""
    result = _Run(reader, request).run()
    _log.info(
        "compute_done",
        blocks=list(result.blocks),
        failed=list(result.failed),
        skipped=dict(result.skipped),
    )
    return result
