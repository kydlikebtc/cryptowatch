"""结构口径对照的两节：各自取数、逐档回放、算出每一格。

**留出集的封条**：开发区终点之后、本机库起点之前的历史一次都不许看。导出目录没有登记终点、或内容
越过了终点，整份拒收，连序列文件都不打开；开发区的表现只算「触发 + 24 小时」不晚于终点的事件，终点
之后的 K 线一根也不留在内存里。

本机近期数据只作近况：不检验，也不参与推荐值的判断。
"""

from __future__ import annotations

import logging
import multiprocessing
from collections.abc import Iterator, Sequence
from concurrent.futures import ProcessPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path
from typing import Final

from common.logging import configure, get_logger
from market.domain_p2 import TIMEFRAME_MS, BarAgg
from market.p4._exchange_io import load_export
from market.p4._longframes import Freshness, LongFrames, LongSeries, build_series, keep_windows
from market.p4._replay_rows import FrameSource
from market.p4.outcomes_replay import measure
from market.ports import Store
from market.rules.structure_model import StructureRules
from market.runtime._structure_replay import RULES_KEPT, Facts, lean_calcs, lean_cfg, replay_facts
from market.runtime._structure_report import Row, Section, Versions, switch_rows
from market.runtime._structure_stats import (
    WINDOW_H,
    Cell,
    Returns,
    Sample,
    adjusted,
    advise,
    gap_between,
    perf_of,
)
from market.runtime._structure_variants import SWITCHES, Variant, variants
from market.runtime.p2.bootstrap import history_params
from market.runtime.p2.calcs import default_calcs
from market.runtime.p2.frames import MINUTE_MS
from market.runtime.p2.history import load_history
from market.runtime.p2.runner import step_times
from market.runtime.tuning import Tuning
from market.sentinel.types import EngineCfg
from quant.evidence import load_evidence
from quant.exchange import Manifest, SeriesFile
from quant.outcomes import OutcomeRules
from quant.series import HOUR_MS, Bar

__all__ = ["CompareError", "Setup", "compare_dev", "compare_recent"]

_log = get_logger("market.structure_compare")
_QUIET: Final = ("market.calc", "market.sentinel", "market.runtime.p2", "sentinelkit")
"""每根 K 线都打 INFO 的几处：几万步的回放里只留 WARNING 以上。"""


@contextmanager
def quiet_logs() -> Iterator[None]:
    """压低逐根 K 线的那几处日志，用完还原：日志级别是整个进程共用的。"""
    loggers = [logging.getLogger(name) for name in _QUIET]
    before = [logger.level for logger in loggers]
    for logger in loggers:
        logger.setLevel(logging.WARNING)
    try:
        yield
    finally:
        for logger, level in zip(loggers, before, strict=True):
            logger.setLevel(level)


class CompareError(Exception):
    """数据不合用，对照做不了。"""


@dataclass(frozen=True, slots=True)
class Setup:
    """对照用的规则与标的，两段历史共用。

    Attributes:
        structure: 现行结构规则（已经打开的口径开关会先还原，见 `variants`）。
        sentinels: 哨兵规则全文；回放只用其中六条。
        outcomes: 事后表现的规则。
        symbol: 标的。
        tuning: 运行时调参（现价与 DVOL 的最大年龄）。
    """

    structure: StructureRules
    sentinels: EngineCfg
    outcomes: OutcomeRules
    symbol: str
    tuning: Tuning

    @property
    def variants(self) -> tuple[Variant, ...]:
        """全部档位，第一个是现状。"""
        return variants(self.structure)

    @property
    def versions(self) -> Versions:
        """写进报告的版本。"""
        return Versions(
            self.variants[0].rules.rule_version, self.sentinels.rule_version,
            self.outcomes.rule_version, self.outcomes.min_n,
        )  # fmt: skip


# ---------------------------------------------------------------- 两段共用
def _bar(bar: BarAgg) -> Bar:
    minutes = TIMEFRAME_MS[bar.timeframe] // MINUTE_MS
    return Bar(bar.open_ms, bar.close_ms, bar.open, bar.high, bar.low, bar.close, bar.vol_base,
               bar.buy_base, bar.sell_base, min(1.0, bar.minutes / minutes))  # fmt: skip


def _replay(setup: Setup, variant: Variant, source: FrameSource, times: range) -> Facts:
    """一档口径走完一段历史，期间不打逐根 K 线的日志。"""
    calcs, cfg = lean_calcs(default_calcs(), variant.rules), lean_cfg(setup.sentinels)
    with quiet_logs():
        return replay_facts(calcs, variant.rules, cfg, setup.symbol, source, times)


def _samples(facts: Facts, returns: Returns) -> dict[str, tuple[Sample, ...]]:
    return {
        rule_id: returns.samples(e for e in facts.events if e.rule_id == rule_id)
        for rule_id in RULES_KEPT
    }


def _rows(
    settings: Sequence[Variant], found: Sequence[Facts], returns: Returns, min_n: int,
    middle_ms: int | None,
) -> tuple[Row, ...]:  # fmt: skip
    """每档一行：各规则的表现，以及与第一档（现状）之差；`middle_ms` 为 None 时不检验。"""
    current = _samples(found[0], returns)
    rows: list[Row] = []
    for variant, facts in zip(settings, found, strict=True):
        samples = _samples(facts, returns)
        perfs = {
            rule_id: perf_of(rule_id, sum(e.rule_id == rule_id for e in facts.events), items, min_n)
            for rule_id, items in samples.items()
        }
        gaps = {} if variant.switch is None else {
            rule_id: gap_between(
                rule_id, current[rule_id], items, min_n=min_n, middle_ms=middle_ms
            )
            for rule_id, items in samples.items()
        }  # fmt: skip
        rows.append(Row(variant, facts, perfs, gaps))
    return tuple(rows)


def _drift(
    bars: Sequence[Bar], span: tuple[int, int], rules: OutcomeRules
) -> tuple[float | None, int]:
    """同期无条件基准：每个正式格起算、做多 24 小时的平均涨跌与格数。"""
    only = rules.model_copy(update={"windows_h": (WINDOW_H,)})
    sums = measure(bars, span, only, "").windows[WINDOW_H]
    return (sums.ret / sums.n if sums.n else None), sums.n


def _section(
    setup: Setup, bars: Sequence[Bar], times: range, found: Sequence[Facts], data_hash: str | None
) -> Section:
    span = (times[0], times[-1])
    returns = Returns(bars, span[1], setup.outcomes)
    middle_ms = None if data_hash is None else sum(span) // 2
    rows = _rows(setup.variants, found, returns, setup.outcomes.min_n, middle_ms)
    drift_pct, drift_n = _drift(bars, span, setup.outcomes)
    return Section(
        "recent" if data_hash is None else "dev", *span, data_hash, drift_pct, drift_n, rows
    )


# ---------------------------------------------------------------- 开发区
def _is_primary(entry: SeriesFile, rules: StructureRules) -> bool:
    """只读主序列的 15m 与 1h：箱体、破位、背离与 24 小时后的价格都只用它。"""
    primary = rules.primary
    return (entry.venue, entry.market) == (primary.venue, primary.market) and entry.tf in (
        "15m", "1h",
    )  # fmt: skip


@lru_cache(maxsize=1)
def _load(directory: Path, rules_json: str) -> LongSeries:
    """读导出；每个进程只读一次，之后各档共用。"""
    rules = StructureRules.model_validate_json(rules_json)
    return build_series(load_export(directory, lambda entry: _is_primary(entry, rules)), rules)


def _check_sealed(manifest: Manifest, dev_end_ms: int) -> None:
    """导出必须带着开发区终点，而且一根都没越过它。

    Raises:
        CompareError: 见模块说明。
    """
    if manifest.dev_end_ms is None:
        raise CompareError(
            "导出的清单里没有登记开发区终点（dev_end_ms），看不出是否混进了留出集；请重新导出"
        )
    if manifest.past_dev_end or manifest.to_ms > dev_end_ms or manifest.dev_end_ms > dev_end_ms:
        raise CompareError(
            f"导出越过了登记的开发区终点 {dev_end_ms}，整份拒收；"
            "请用 research export bars --to 2025-07-31T12:00 重新导出"
        )


def _times(first_ms: int, last_ms: int) -> range:
    """每小时一步。"""
    times = step_times(first_ms, last_ms, HOUR_MS)
    if not times:
        raise CompareError("这段历史还不到一小时，没有可回放的")
    return times


def _dev_times(series: LongSeries, rules: StructureRules, end_ms: int) -> range:
    primary = rules.primary
    quarters = series.bars[primary.venue, primary.market, "15m"]
    hours = series.bars.get((primary.venue, primary.market, "1h"), quarters)
    first_ms = min(quarters[0].open_ms, hours[0].open_ms)
    return _times(first_ms, min(quarters[-1].close_ms, end_ms))


def _replay_dev(directory: Path, setup: Setup, end_ms: int, variant: Variant) -> Facts:
    """一档口径走完开发区。在工作进程里跑，参数都能序列化。"""
    base = setup.variants[0].rules
    series = _load(directory, base.model_dump_json())
    cfg, rules = lean_cfg(setup.sentinels), variant.rules
    frames = LongFrames(
        series, rules, Freshness.of(setup.tuning), keep_windows(rules, cfg, setup.tuning)
    )
    return _replay(setup, variant, frames, _dev_times(series, rules, end_ms))


def _start_worker() -> None:
    """子进程不继承日志配置，各自配一次。"""
    configure("market")


def _replay_all(directory: Path, setup: Setup, end_ms: int, jobs: int) -> list[Facts]:
    """全部档位，结果按档位顺序；进程数不影响结果。"""
    if jobs == 1:
        return [_replay_dev(directory, setup, end_ms, variant) for variant in setup.variants]
    try:
        context = multiprocessing.get_context("spawn")
        pool = ProcessPoolExecutor(jobs, mp_context=context, initializer=_start_worker)
    except OSError as exc:
        raise CompareError(f"开不了并行进程（{exc}），请加 --jobs 1 重跑") from exc
    with pool:
        futures = [
            pool.submit(_replay_dev, directory, setup, end_ms, variant)
            for variant in setup.variants
        ]
        return [future.result() for future in futures]


def _advice(section: Section, min_n: int) -> Section:
    """校正全部格子、填回各行，并给出四处开关的推荐值。"""
    cells = adjusted([
        Cell(switch_id, row.variant.value, row.perfs[rule_id], row.gaps[rule_id])
        for switch_id, switch in SWITCHES.items()
        for row in switch_rows(section, switch_id)
        for rule_id in switch.judged
    ])  # fmt: skip
    fixed = {(cell.switch, cell.value, cell.gap.rule_id): cell.gap for cell in cells}
    rows = tuple(
        replace(row, gaps={
            rule_id: fixed.get((row.variant.switch, row.variant.value, rule_id), gap)
            for rule_id, gap in row.gaps.items()
        }) if row.variant.switch is not None else row
        for row in section.rows
    )  # fmt: skip
    advice = tuple(
        advise(switch_id, [cell for cell in cells if cell.switch == switch_id], min_n)
        for switch_id in SWITCHES
    )
    return replace(section, rows=rows, advice=advice)


def compare_dev(
    directory: Path, setup: Setup, jobs: int, *, dev_end_ms: int | None = None
) -> Section:
    """开发区一节。

    Args:
        directory: `research export bars` 的导出目录。
        jobs: 并行进程数；1 表示就在当前进程里跑。
        dev_end_ms: 登记的开发区终点；缺省取随包发布的证据文件。

    Raises:
        CompareError: 导出越界、没有登记终点或标的不符。
        ExchangeFileError: 导出不完整、内容与清单不符或没有主序列。
    """
    end_ms = load_evidence().dev_end_ms if dev_end_ms is None else dev_end_ms
    manifest = load_export(directory, lambda _entry: False).manifest
    _check_sealed(manifest, end_ms)  # 先验封条，再打开任何一条序列
    if manifest.symbol != setup.symbol:
        raise CompareError(f"导出属于 {manifest.symbol}，当前标的是 {setup.symbol}")
    _log.info("structure_compare_started", section="dev", variants=len(setup.variants), jobs=jobs,
              data_hash=manifest.data_hash, to_ms=manifest.to_ms, dev_end_ms=end_ms)  # fmt: skip
    found = _replay_all(directory, setup, end_ms, jobs)
    base = setup.variants[0].rules
    series = _load(directory, base.model_dump_json())
    quarters = series.bars[base.primary.venue, base.primary.market, "15m"]
    bars = tuple(_bar(bar) for bar in quarters if bar.close_ms <= end_ms)
    section = _section(setup, bars, _dev_times(series, base, end_ms), found, series.data_hash)
    return _advice(section, setup.outcomes.min_n)


# ---------------------------------------------------------------- 本机近期数据
def compare_recent(store: Store, setup: Setup, now_ms: int) -> Section:
    """本机近期数据一节：行情库里现有的那一段，各档共用一份读进内存的历史。

    Raises:
        CompareError: 库里没有主序列的 1 分钟条。
    """
    base = setup.variants[0].rules
    history = load_history(store, base, setup.symbol, history_params(now_ms, setup.tuning))
    if history.first_ms is None or history.last_ms is None:
        raise CompareError("行情库里没有主序列的 1 分钟 K 线，近期数据一节做不了")
    times = _times(history.first_ms, history.last_ms)
    _log.info("structure_compare_started", section="recent", variants=len(setup.variants),
              from_ms=times[0], to_ms=times[-1])  # fmt: skip
    found = [_replay(setup, variant, history, times) for variant in setup.variants]
    last = history.frame(times[-1])
    quarters = last.bars(base.primary.venue, base.primary.market, "15m")
    return _section(setup, tuple(map(_bar, quarters)), times, found, None)
