"""采集阶段：每所「全市场 → 粗筛 → 深扫 → 评分」，各所同时进行、各有时间预算。

一个交易所整体失败、单个标的缺数据都不抛异常，记日志并写进 `ExchangeScan`。
主机休眠的识别（`Attempt`）也在这里：睡过的那一份不能用。
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Final, cast, get_args

from common.clock import Clock
from common.logging import get_logger
from contract import Exchange, SqueezeCandidate, SqueezeRules
from squeeze.candidate import Facts, measure, score_facts
from squeeze.domain import DeepRow, ExchangeCollector, MarketRow
from squeeze.prescreen import select_for_deep
from squeeze.source_state import describe_error, drain_errors
from squeeze.spells import understated
from squeeze.storage import ContractKey

_log = get_logger(__name__)
_EXCHANGES: Final[tuple[str, ...]] = get_args(Exchange)
_MAX_IDS_IN_ERROR: Final = 5
_PAUSE_SLACK_MS: Final = 60_000
MAX_ATTEMPTS: Final = 3
_NO_PRICES: Final[Mapping[str, float]] = MappingProxyType({})
_NO_PAST: Final[Mapping[Exchange, Mapping[str, float]]] = MappingProxyType({})


class ScanInterruptedError(RuntimeError):
    """一再被主机休眠打断，这一轮不要了。"""


@dataclass(frozen=True, slots=True)
class ExchangeScan:
    """一个交易所本轮的结果。"""

    exchange: Exchange
    universe: int = 0
    candidates: tuple[SqueezeCandidate, ...] = ()
    errors: tuple[str, ...] = ()
    failure: str | None = None
    """该所本轮整体失败（全市场 / 深扫失败或超时）的原因；非空时数据源健康强制判为不可用。"""
    understated: frozenset[ContractKey] = frozenset()
    """评分输入不全、分数可能偏低的合约（见 `squeeze.spells`）。"""
    prescreened: int = 0
    """粗筛入围、要去深扫的合约数。"""
    facts: tuple[Facts, ...] = ()
    """评出分数的合约的测量值，与 `candidates` 一一对应；留存供离线重打分。"""
    prices: Mapping[str, float] = field(default_factory=dict)
    """全市场的最新价（合约标识 → 价格），含没入围深扫的；深扫失败时照样有。"""

    @property
    def collected(self) -> bool:
        """这一所采到了：评出了合约，或全市场正常、只是没有合约入围（规则严、行情淡）。"""
        return bool(self.candidates) or (self.failure is None and self.prescreened == 0)


@dataclass(frozen=True, slots=True)
class ScanBudget:
    """一轮扫描的时间预算（秒）；None 表示不限。"""

    exchange_s: float | None = None
    """单个交易所「全市场 + 现货清单 + 深扫」的上限；超时只丢这一所本轮的结果。"""

    def __post_init__(self) -> None:
        if self.exchange_s is not None and self.exchange_s <= 0:
            raise ValueError(f"exchange_s 必须为正: {self.exchange_s}")


def exchange_of(collector: ExchangeCollector) -> Exchange:
    if collector.name not in _EXCHANGES:
        raise ValueError(f"未知的交易所: {collector.name!r}（支持: {', '.join(_EXCHANGES)}）")
    return cast("Exchange", collector.name)


async def _spot_bases(collector: ExchangeCollector) -> tuple[frozenset[str] | None, str | None]:
    """现货 base 清单；失败时返回 (None, 错误描述)。"""
    try:
        return await collector.fetch_spot_bases(), None
    except Exception as exc:
        _log.exception("spot_bases_failed", exchange=collector.name)
        reason = describe_error(exc)
        return None, f"{collector.name}: 现货清单获取失败，本轮按有现货处理（{reason}）"


@dataclass(frozen=True, slots=True)
class _Scored:
    """深扫回来的合约评分之后的结果；`facts` 与 `candidates` 一一对应。"""

    facts: tuple[Facts, ...]
    candidates: tuple[SqueezeCandidate, ...]
    failed: tuple[str, ...]
    """缺行或评分失败的合约。"""


def _score_rows(
    picked: Sequence[MarketRow],
    deep_rows: Sequence[DeepRow],
    spot: frozenset[str] | None,
    rules: SqueezeRules,
    now_ms: int,
    past: Mapping[str, float],
) -> _Scored:
    """给深扫回来的合约评分；缺行或评分失败的合约另外列出。`past` 是 4 小时前的价格。"""
    deep_by_id = {d.inst_id: d for d in deep_rows}
    scored: list[tuple[Facts, SqueezeCandidate]] = []
    failed: list[str] = []
    for market in picked:
        deep = deep_by_id.get(market.inst_id)
        if deep is None:
            failed.append(market.inst_id)
            continue
        has_spot = True if spot is None else market.sym in spot
        try:
            facts = measure(
                market,
                deep,
                has_spot,
                spot_known=spot is not None,
                now_ms=now_ms,
                past_price=past.get(market.inst_id),
            )
            scored.append((facts, score_facts(facts, rules, updated_ms=now_ms)))
        except ValueError:  # 含 pydantic.ValidationError：脏数据只丢这一个合约
            _log.exception(
                "candidate_build_failed", exchange=market.exchange, inst_id=market.inst_id
            )
            failed.append(market.inst_id)
    return _Scored(tuple(f for f, _ in scored), tuple(c for _, c in scored), tuple(failed))


def _score_errors(exchange: Exchange, failed: Sequence[str]) -> tuple[str, ...]:
    if not failed:
        return ()
    shown = ", ".join(failed[:_MAX_IDS_IN_ERROR])
    more = "" if len(failed) <= _MAX_IDS_IN_ERROR else f" 等 {len(failed)} 个"
    _log.warning("deep_rows_missing", exchange=exchange, count=len(failed), inst_ids=failed)
    return (f"{exchange}: 深扫缺失或数据异常，已跳过 {shown}{more}",)


def _chg_4h_sources(facts: Sequence[Facts], past: Mapping[str, float]) -> dict[str, int]:
    """4 小时涨跌各有几个取自真实价、几个是估算；其余没有这一项。只供日志。"""
    known = [f.inst_id in past for f in facts if f.chg_4h_pct is not None]
    return {"chg_4h_from_rounds": sum(known), "chg_4h_estimated": len(known) - sum(known)}


async def scan_exchange(
    collector: ExchangeCollector,
    rules: SqueezeRules,
    now_ms: int,
    past: Mapping[str, float] = _NO_PRICES,
) -> ExchangeScan:
    """扫描一个交易所；任何失败都转成 `errors`，不抛异常。

    `past` 是该所 4 小时前的价格（合约标识 → 价格），没有的合约按 K 线估算。
    """
    exchange = exchange_of(collector)
    try:
        universe = await collector.fetch_universe()
    except Exception as exc:
        _log.exception("universe_failed", exchange=exchange)
        failure = f"{exchange}: 全市场行情获取失败（{describe_error(exc)}）"
        return ExchangeScan(exchange, errors=(failure,), failure=failure)
    if not universe:
        # 一个 USDT 永续都没有：不是「没有候选」，而是响应结构变了或被整体过滤掉了。
        _log.error("universe_empty", exchange=exchange)
        failure = f"{exchange}: 全市场行情为空（响应结构可能已变化）"
        return ExchangeScan(exchange, errors=(failure,), failure=failure)
    spot, spot_error = await _spot_bases(collector)
    errors = [spot_error] if spot_error else []
    # 现货清单缺失时用空集粗筛会让所有合约都以「无现货」入围，所以此时关掉该条件。
    prefilter = rules.prefilter
    if spot is None:
        prefilter = prefilter.model_copy(update={"include_no_spot": False})
    picked = select_for_deep(universe, spot or frozenset(), prefilter)
    prices = {m.inst_id: m.price for m in universe if m.price > 0}
    try:
        deep_rows = await collector.fetch_deep([m.inst_id for m in picked]) if picked else []
    except Exception as exc:
        _log.exception("deep_failed", exchange=exchange, requested=len(picked))
        failure = f"{exchange}: 深扫失败（{describe_error(exc)}）"
        return ExchangeScan(
            exchange,
            universe=len(universe),
            errors=(*errors, failure),
            failure=failure,
            prices=prices,
        )
    scored = _score_rows(picked, deep_rows, spot, rules, now_ms, past)
    score_errors = _score_errors(exchange, scored.failed)
    _log.info(
        "exchange_scanned",
        exchange=exchange,
        universe=len(universe),
        prescreened=len(picked),
        deep_returned=len(deep_rows),
        scored=len(scored.candidates),
        missing_inputs=sum(bool(c.missing_factors) for c in scored.candidates),
        errors=len(errors) + len(score_errors),
        **_chg_4h_sources(scored.facts, past),
    )
    return ExchangeScan(
        exchange,
        universe=len(universe),
        candidates=scored.candidates,
        errors=(*errors, *score_errors),
        understated=understated(scored.candidates, spot_known=spot is not None),
        prescreened=len(picked),
        facts=scored.facts,
        prices=prices,
    )


async def _scan_within_budget(
    collector: ExchangeCollector,
    rules: SqueezeRules,
    now_ms: int,
    budget: ScanBudget,
    past: Mapping[str, float],
) -> ExchangeScan:
    """给 `scan_exchange` 套上时间预算：一所慢失败不能拖住另一所已经扫完的结果。"""
    if budget.exchange_s is None:
        return await scan_exchange(collector, rules, now_ms, past)
    try:
        return await asyncio.wait_for(
            scan_exchange(collector, rules, now_ms, past), timeout=budget.exchange_s
        )
    except TimeoutError:
        exchange = exchange_of(collector)
        _log.error("exchange_scan_timed_out", exchange=exchange, budget_s=budget.exchange_s)
        failure = f"{exchange}: 本轮扫描超时（预算 {budget.exchange_s:g} 秒），已放弃该所本轮结果"
        return ExchangeScan(exchange, errors=(failure,), failure=failure)


async def collect(
    collectors: Sequence[ExchangeCollector],
    rules: SqueezeRules,
    now_ms: int,
    budget: ScanBudget,
    past: Mapping[Exchange, Mapping[str, float]] = _NO_PAST,
) -> tuple[ExchangeScan, ...]:
    """各所同时采集，结果与 `collectors` 同序；`past` 是各所 4 小时前的价格。"""
    scans = await asyncio.gather(
        *(
            _scan_within_budget(c, rules, now_ms, budget, past.get(exchange_of(c), _NO_PRICES))
            for c in collectors
        )
    )
    return tuple(scans)


@dataclass(frozen=True, slots=True)
class Attempt:
    """一轮里的一次尝试（从采集到回填），被主机休眠打断就作废、从头再来。

    各步都有时间预算，但它用的时钟在主机休眠时不走：睡了几小时再醒来，会把睡前的行情与醒后的混在一起，
    信号的时刻也停在睡前。墙上时间超出预算就说明睡过。
    """

    number: int
    clock: Clock
    started_ms: int

    def void_if_slept(
        self, stage: str, budget_s: float | None, collectors: Sequence[ExchangeCollector]
    ) -> bool:
        """到目前为止是否睡过；睡过就记日志，并清掉采集器为这一份攒下的错误。

        Args:
            stage: 刚做完的一步。
            budget_s: 从头到这一步的预算之和；None 表示不限，也就无从判断。
        """
        elapsed_ms = self.clock.now_ms() - self.started_ms
        if budget_s is None or elapsed_ms <= budget_s * 1000 + _PAUSE_SLACK_MS:
            return False
        _log.warning(
            "scan_interrupted",
            stage=stage,
            attempt=self.number,
            max_attempts=MAX_ATTEMPTS,
            started_ms=self.started_ms,
            elapsed_s=elapsed_ms // 1000,
            budget_s=budget_s,
            errors_dropped=sum(len(drain_errors(c)) for c in collectors),
            decision="collect_again" if self.number < MAX_ATTEMPTS else "give_up_round",
        )
        return True


def attempts(clock: Clock) -> Iterator[Attempt]:
    """一轮最多 `MAX_ATTEMPTS` 次尝试，每次都从此刻重新计时。"""
    for number in range(1, MAX_ATTEMPTS + 1):
        yield Attempt(number, clock, clock.now_ms())
