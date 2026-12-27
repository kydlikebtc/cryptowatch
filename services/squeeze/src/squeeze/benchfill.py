"""补算同期基准：给已回填、但缺 BTC 或同所等权收益的归因补上（P6 规格第 5 节）。

    python -m squeeze.benchfill [--db sqlite:///路径] [--dry-run]

常驻服务用自己留存的每轮价格算基准，只有两种情况要补：加这项功能之前的旧信号，以及停机或断网跨过窗口末端
的信号。常驻服务自己会定时补最近十天的（`squeeze.autofill`），这条命令用来补更早的，或关掉自动补时用。
这里改用两所公开的 15 分钟 K 线，口径同 `squeeze.benchmarks`，差别只在：

- 触发时刻落在一根 K 线中间时，起点价按开盘与收盘线性插值；终点价是窗口最后一根的收盘价。
- 触发那一轮的扫描名单没留存时，用 K 线重算当时的 24 小时成交额与涨跌幅，再按现行粗筛条件重新
  挑一遍。当时的资金费率取不到，不按它入围；现货清单用现在的；已下架的合约不在其中。所以名单是近似的。

可以反复执行：只填空着的，已有的值不覆盖，取不到的保持为空。请求速度压得很低，与常驻服务共用同一个
出口地址时也不会挤占它的额度；某个窗口末端的 K 线拿不到时留空，下次执行再试。
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections.abc import Awaitable, Callable, Coroutine, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

from pydantic import ValidationError

from common.clock import SystemClock
from common.logging import get_logger
from contract import Exchange, PrefilterRules
from squeeze.benchmarks import BTC_INST_IDS, measure_benchmark
from squeeze.domain import ExchangeCollector, Kline, MarketRow
from squeeze.prescreen import select_for_deep
from squeeze.rules import RulesError, load_rules
from squeeze.source_state import describe_error
from squeeze.storage import (
    ArchiveRepo,
    BenchmarkGap,
    RoundPrices,
    SqueezeRepo,
    StorageError,
    create_db_engine,
    open_read_only,
)
from squeeze.tools import EXIT_CONFIG, EXIT_FAILED, EXIT_OK, ToolSettings, start_logging
from squeeze.windows import HOUR_MS, KLINE_15M_MS, window_bounds
from squeeze.wiring import close_collectors

_log = get_logger("squeeze.benchfill")

Sleep = Callable[[float], Awaitable[None]]

_DAY_MS: Final = 24 * HOUR_MS
_MAX_BATCH_SPAN_MS: Final = 3 * _DAY_MS
"""一批里触发时刻最多跨这么久：再长，一次要拉的 K 线页数就上去了。"""
_MAX_STREAK: Final = 5
"""一所连续这么多个合约拉不到 K 线就先停手：多半是网络断了或被限流，不空耗额度。"""
_MAX_PASSES: Final = 4
_PAUSE_S: Final = 30.0
"""没取到的歇这么久再取一遍；网络短暂断开不必从头再来。"""
_MAX_MISSING_SHARE: Final = 0.05
"""几遍下来仍缺这么多合约，算出来的等权收益不可信，这一所本次不写。"""
_PROGRESS_EVERY: Final = 100
_GENTLE: Final[dict[str, float]] = {
    "binance_weight_per_s": 5.0,
    "binance_weight_burst": 10.0,
    "klines_15m_page": 499,  # 币安按每页根数计权重，499 根以内是 2
    "okx_public_rps": 3.0,
    "okx_public_burst": 3.0,
    "okx_candles_page": 300,
}
"""限速：币安约占每分钟额度的八分之一，OKX 历史 K 线约占三分之一。"""


@dataclass(frozen=True, slots=True)
class _Track:
    """一个合约在这一批里用得上的价位。"""

    market: MarketRow
    """现在的行情行，只取它的标识。"""
    starts: Mapping[int, MarketRow]
    """触发时刻 → 当时的价格、24 小时涨跌幅与成交额。"""
    ends: Mapping[int, float]
    """窗口末端 → 收盘价。"""


@dataclass(frozen=True, slots=True)
class _Batch:
    """触发时刻相近的一批缺口，合起来拉一次 K 线。"""

    gaps: tuple[BenchmarkGap, ...]

    @property
    def triggers(self) -> tuple[int, ...]:
        return tuple(sorted({g.triggered_ms for g in self.gaps}))

    @property
    def ends(self) -> tuple[int, ...]:
        return tuple(sorted({window_bounds(g.triggered_ms, g.window_h)[1] for g in self.gaps}))


@dataclass(frozen=True, slots=True)
class FillReport:
    """补算的结果，单位是「信号 × 窗口」。"""

    gaps: int = 0
    completed: int = 0
    """两种基准都齐了的。"""
    partial: int = 0
    """只补上一种的。"""
    empty: int = 0
    failed_exchanges: tuple[str, ...] = ()


def plan_batches(gaps: Sequence[BenchmarkGap]) -> tuple[_Batch, ...]:
    """把一所的缺口按触发时刻分批；入参按触发时刻升序。"""
    batches: list[list[BenchmarkGap]] = []
    for gap in gaps:
        if not batches or gap.triggered_ms - batches[-1][0].triggered_ms > _MAX_BATCH_SPAN_MS:
            batches.append([])
        batches[-1].append(gap)
    return tuple(_Batch(tuple(batch)) for batch in batches)


def _price_at(bars: Mapping[int, Kline], at_ms: int) -> float | None:
    """某一时刻的价格：落在哪根 K 线里就在它的开盘与收盘之间线性插值。"""
    open_ms = at_ms // KLINE_15M_MS * KLINE_15M_MS
    bar = bars.get(open_ms)
    if bar is None:
        return None
    return bar.open + (bar.close - bar.open) * (at_ms - open_ms) / KLINE_15M_MS


def _state_at(market: MarketRow, bars: Mapping[int, Kline], at_ms: int) -> MarketRow | None:
    """触发时刻的行情行；没有当时价格的返回 None，上市不满一天的按已有的部分算。"""
    price = _price_at(bars, at_ms)
    if price is None or price <= 0:
        return None
    last_open = at_ms // KLINE_15M_MS * KLINE_15M_MS
    day = [bars[t] for t in range(last_open - _DAY_MS, last_open, KLINE_15M_MS) if t in bars]
    before = _price_at(bars, at_ms - _DAY_MS) or (day[0].open if day else price)
    return MarketRow(
        exchange=market.exchange,
        sym=market.sym,
        inst_id=market.inst_id,
        price=price,
        chg_24h_pct=(price / before - 1) * 100 if before > 0 else 0.0,
        vol_24h_usd=sum(k.vol_usd or 0.0 for k in day),
    )


def _track(market: MarketRow, klines: Sequence[Kline], batch: _Batch) -> _Track:
    bars = {k.open_ms: k for k in klines}
    states = {t: _state_at(market, bars, t) for t in batch.triggers}
    last = {end: bars.get(end - KLINE_15M_MS) for end in batch.ends}
    return _Track(
        market=market,
        starts={t: state for t, state in states.items() if state is not None},
        ends={end: bar.close for end, bar in last.items() if bar is not None},
    )


class _ExchangeFiller:
    """补一个交易所的缺口。"""

    def __init__(
        self,
        archive: ArchiveRepo,
        collector: ExchangeCollector,
        prefilter: PrefilterRules,
        sleep: Sleep,
    ) -> None:
        self._archive = archive
        self._collector = collector
        self._prefilter = prefilter
        self._sleep = sleep

    async def fill(self, gaps: Sequence[BenchmarkGap]) -> FillReport:
        """逐批补；一批取数失败不影响已经写下的。"""
        name = self._collector.name
        universe = await self._collector.fetch_universe()
        spot = await self._collector.fetch_spot_bases()
        report = FillReport(gaps=len(gaps))
        for batch in plan_batches(gaps):
            tracks = await self._fetch(universe, batch)
            if tracks is None:
                return _merge(report, FillReport(failed_exchanges=(name,)))
            report = _merge(report, self._settle(batch, tracks, spot))
        return report

    def _kept(self, exchange: Exchange, triggered_ms: int) -> RoundPrices | None:
        """触发那一轮的留存；没有扫描名单或内容损坏时当作没有。"""
        try:
            found = self._archive.prices_near(exchange, triggered_ms, 0)
        except ValueError as exc:
            _log.error(
                "benchfill_snapshot_broken",
                exchange=exchange,
                triggered_ms=triggered_ms,
                error=str(exc),
            )
            return None
        return found if found is not None and found.scanned else None

    async def _fetch(
        self, universe: Sequence[MarketRow], batch: _Batch
    ) -> dict[str, _Track] | None:
        """这一批用得上的合约的价位；缺得太多返回 None。"""
        exchange = batch.gaps[0].exchange
        kept = [self._kept(exchange, t) for t in batch.triggers]
        rebuild = any(k is None for k in kept)
        wanted = {BTC_INST_IDS[exchange], *(m for k in kept if k is not None for m in k.scanned)}
        markets = [m for m in universe if rebuild or m.inst_id in wanted]
        start_ms = batch.triggers[0] // KLINE_15M_MS * KLINE_15M_MS - (_DAY_MS if rebuild else 0)
        log = _log.bind(exchange=exchange, contracts=len(markets))
        log.info(
            "benchfill_batch",
            gaps=len(batch.gaps),
            triggers=len(batch.triggers),
            rebuild_members=rebuild,
            span_h=round((batch.ends[-1] - start_ms) / HOUR_MS, 1),
        )
        tracks: dict[str, _Track] = {}
        for attempt in range(_MAX_PASSES):
            left = [m for m in markets if m.inst_id not in tracks]
            if attempt and left:
                log.warning("benchfill_pause", left=len(left), pause_s=_PAUSE_S)
                await self._sleep(_PAUSE_S)
            await self._one_pass(left, start_ms, batch, tracks)
        missing = [m.inst_id for m in markets if m.inst_id not in tracks]
        if len(missing) > _MAX_MISSING_SHARE * len(markets):
            log.error("benchfill_exchange_gave_up", missing=len(missing))
            return None
        if missing:
            log.warning("benchfill_contracts_missing", count=len(missing), inst_ids=missing)
        return tracks

    async def _one_pass(
        self,
        markets: Sequence[MarketRow],
        start_ms: int,
        batch: _Batch,
        tracks: dict[str, _Track],
    ) -> None:
        """逐个合约取一遍，取到的放进 `tracks`；连续失败太多就提前结束这一遍。"""
        streak = 0
        for market in markets:
            try:
                klines = await self._collector.fetch_klines_15m(
                    market.inst_id, start_ms, batch.ends[-1]
                )
            except Exception as exc:  # 单个合约失败不影响其余
                streak += 1
                _log.warning(
                    "benchfill_klines_failed",
                    exchange=self._collector.name,
                    inst_id=market.inst_id,
                    streak=streak,
                    error=describe_error(exc),
                )
                if streak >= _MAX_STREAK:
                    return
                continue
            streak = 0
            tracks[market.inst_id] = _track(market, klines, batch)
            if len(tracks) % _PROGRESS_EVERY == 0:
                _log.info("benchfill_progress", exchange=self._collector.name, done=len(tracks))

    def _members(
        self,
        exchange: Exchange,
        triggered_ms: int,
        tracks: Mapping[str, _Track],
        spot: frozenset[str],
    ) -> tuple[tuple[str, ...], dict[str, float]]:
        """等权收益的成员与起点价：有留存用留存的，没有就重算粗筛。"""
        kept = self._kept(exchange, triggered_ms)
        if kept is not None:
            return kept.scanned, dict(kept.prices)
        rows = [t.starts[triggered_ms] for t in tracks.values() if triggered_ms in t.starts]
        members = tuple(r.inst_id for r in select_for_deep(rows, spot, self._prefilter))
        _log.info(
            "benchfill_members_rebuilt",
            exchange=exchange,
            triggered_ms=triggered_ms,
            universe=len(rows),
            members=len(members),
        )
        return members, {r.inst_id: r.price for r in rows}

    def _settle(
        self, batch: _Batch, tracks: Mapping[str, _Track], spot: frozenset[str]
    ) -> FillReport:
        """算出这一批的基准并写库。"""
        exchange = batch.gaps[0].exchange
        starts = {t: self._members(exchange, t, tracks, spot) for t in batch.triggers}
        completed = partial = empty = 0
        for gap in batch.gaps:
            _, end_ms = window_bounds(gap.triggered_ms, gap.window_h)
            members, start = starts[gap.triggered_ms]
            end = {name: t.ends[end_ms] for name, t in tracks.items() if end_ms in t.ends}
            found = measure_benchmark(exchange, members, start, end)
            wrote = self._archive.fill_benchmark(gap.signal_id, gap.window_h, found)
            has_btc = found.btc_ret_pct is not None or gap.known.btc_ret_pct is not None
            has_peers = found.peers_ret_pct is not None or gap.known.peers_ret_pct is not None
            completed += has_btc and has_peers
            partial += wrote and has_btc != has_peers
            empty += not wrote
            _log.debug(
                "benchfill_window",
                signal_id=gap.signal_id,
                window_h=gap.window_h,
                btc_ret_pct=found.btc_ret_pct,
                peers_ret_pct=found.peers_ret_pct,
                peers_n=found.peers_n,
            )
        return FillReport(completed=completed, partial=partial, empty=empty)


def _merge(a: FillReport, b: FillReport) -> FillReport:
    return FillReport(
        gaps=a.gaps + b.gaps,
        completed=a.completed + b.completed,
        partial=a.partial + b.partial,
        empty=a.empty + b.empty,
        failed_exchanges=(*a.failed_exchanges, *b.failed_exchanges),
    )


async def _all_or_stop(jobs: Sequence[Coroutine[Any, Any, FillReport]]) -> list[FillReport]:
    """同时跑；有一个抛异常就把其余的也停掉再抛，不留在后台接着用已经关掉的连接。"""
    tasks = [asyncio.create_task(job) for job in jobs]
    try:
        return await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def benchfill(
    repo: SqueezeRepo,
    collectors: Sequence[ExchangeCollector],
    prefilter: PrefilterRules,
    *,
    gaps: Sequence[BenchmarkGap] | None = None,
    sleep: Sleep = asyncio.sleep,
) -> FillReport:
    """补缺口；一个交易所失败不影响另一个。

    `gaps` 是要补的缺口，按触发时刻升序；不给就补库里全部的。

    Raises:
        StorageError: 写库失败；另一所也随之停下。
    """
    wanted = repo.archive.benchmark_gaps() if gaps is None else tuple(gaps)

    async def one(collector: ExchangeCollector) -> FillReport:
        mine = [g for g in wanted if g.exchange == collector.name]
        if not mine:
            return FillReport()
        try:
            filler = _ExchangeFiller(repo.archive, collector, prefilter, sleep)
            return await filler.fill(mine)
        except StorageError:
            raise
        except Exception:  # 全市场行情或现货清单取不到
            _log.exception("benchfill_exchange_failed", exchange=collector.name)
            return FillReport(gaps=len(mine), failed_exchanges=(collector.name,))

    report = FillReport()
    for part in await _all_or_stop([one(c) for c in collectors]):
        report = _merge(report, part)
    _log.info(
        "benchfill_done",
        gaps=report.gaps,
        completed=report.completed,
        partial=report.partial,
        empty=report.empty,
        failed_exchanges=list(report.failed_exchanges),
    )
    return report


def build_gentle_collectors() -> tuple[ExchangeCollector, ...]:
    """限速压得很低的两所采集器；代理等其余参数同常驻服务。"""
    from squeeze.collectors import (
        CollectorSettings,
        build_binance_collector,
        build_okx_collector,
    )

    base = CollectorSettings()
    settings = CollectorSettings.model_validate({**base.model_dump(), **_GENTLE})
    clock = SystemClock()
    return (
        build_binance_collector(settings, clock=clock),
        build_okx_collector(settings, clock=clock),
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m squeeze.benchfill", description="给缺同期基准的信号补算 BTC 与同所等权收益"
    )
    parser.add_argument("--db", help="数据库地址，缺省取 SQUEEZE_DB_URL")
    parser.add_argument(
        "--dry-run", action="store_true", help="只数还缺多少：只读打开，不联网也不写库"
    )
    return parser


async def _run(repo: SqueezeRepo, prefilter: PrefilterRules) -> int:
    collectors = build_gentle_collectors()
    try:
        report = await benchfill(repo, collectors, prefilter)
    finally:
        await close_collectors(collectors)
    _say(
        f"缺基准的归因 {report.gaps} 条：补齐 {report.completed}，只补上一种 {report.partial}，"
        f"仍为空 {report.empty}"
    )
    if report.failed_exchanges:
        _say(f"取数失败的交易所：{'、'.join(report.failed_exchanges)}；稍后重新执行即可")
        return EXIT_FAILED
    return EXIT_OK


def _open_repo(url: str, *, dry_run: bool) -> SqueezeRepo:
    """打开已经升级好的库；`dry_run` 时只读。

    建库与升级都留给常驻服务：旧服务还开着时被这条命令升了级，它重启就会打不开自己的库。

    Raises:
        StorageError: 库不存在、打不开，或表结构版本与代码不一致。
    """
    reader = open_read_only(url)
    if dry_run:
        return SqueezeRepo(reader)
    reader.dispose()
    return SqueezeRepo(create_db_engine(url))


def _say(text: str) -> None:
    sys.stdout.write(f"{text}\n")


def main(argv: Sequence[str] | None = None) -> int:
    args: Any = build_parser().parse_args(argv)
    start_logging("squeeze-benchfill")
    try:
        settings = ToolSettings()
        rules = load_rules(settings.rules_path)
        repo = _open_repo(args.db or settings.db_url, dry_run=args.dry_run)
    except (ValidationError, RulesError) as exc:
        _log.error("config_error", error=type(exc).__name__, detail=str(exc))
        return EXIT_CONFIG
    except StorageError as exc:
        _log.error("command_failed", error=str(exc))
        return EXIT_FAILED
    try:
        if args.dry_run:
            _say(f"缺基准的归因 {len(repo.archive.benchmark_gaps())} 条")
            return EXIT_OK
        return asyncio.run(_run(repo, rules.prefilter))
    except StorageError as exc:
        _log.error("command_failed", error=str(exc))
        return EXIT_FAILED
    finally:
        repo.close()


if __name__ == "__main__":
    sys.exit(main())
