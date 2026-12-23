"""文件交换测试的造数据小工具：长历史 K 线与点、长回放产物目录、线上面板文件。"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from common.clock import FixedClock
from quant.exchange import (
    EVENTS_FILE,
    EXCHANGE_FORMAT,
    METRICS_FILE,
    PIVOTS_FILE,
    SUMMARY_FILE,
    MetricLine,
    PanelFileMeta,
    PanelLine,
    PivotLine,
    ProductFile,
    ReplaySummary,
    RuleGap,
    dump_note,
    encode_event,
    encode_metric,
    encode_panel_line,
    encode_pivot,
    lines_checksum,
    panel_meta_name,
)
from quant.factors.spec import FactorValue, Origin
from quant.outcomes import OutcomeEvent
from quant.series import DAY_MS, HOUR_MS, TF_MS, Bar, Point, Tf, is_official
from research.commands import CommandContext
from research.config import Settings
from research.storage.engine import ResearchStore, open_store

T0 = 1_609_459_200_000  # 2021-01-01 00:00 UTC
NOW = T0 + 400 * DAY_MS


def context(tmp_path: Path) -> CommandContext:
    settings = Settings(RESEARCH_DB_URL=f"sqlite:///{tmp_path / 'research.db'}")
    return CommandContext(settings, FixedClock(NOW))


def file_store(ctx: CommandContext) -> ResearchStore:
    return open_store(ctx.settings.db_url)


def make_bars(tf: Tf, count: int, *, flow: bool = True, start_ms: int = T0) -> list[Bar]:
    step = TF_MS[tf]
    out = []
    for i in range(count):
        close = 30_000.1 + i * 0.3
        buy = 6.25 if flow else None
        out.append(
            Bar(start_ms + i * step, start_ms + (i + 1) * step, close - 1, close + 2, close - 3,
                close, 10.5, buy, None if buy is None else 4.25, 1.0)
        )  # fmt: skip
    return out


def seed_history(store: ResearchStore, hours: int = 48) -> None:
    """两条 K 线、三条点序列（其中一条是上次导入的 `p2.*`）。"""
    store.series.upsert_bars("binance", "perp", "BTC", "15m", make_bars("15m", hours * 4))
    store.series.upsert_bars("bybit", "perp", "BTC", "1h", make_bars("1h", hours, flow=False))
    oi = [Point(T0 + i * HOUR_MS, T0 + i * HOUR_MS, 50_000.0 + i, None) for i in range(1, hours)]
    store.series.upsert_points("oi_base:bybit", "BTC", oi)
    store.series.upsert_points("dvol", "BTC", [Point(T0 + HOUR_MS, T0 + HOUR_MS, 61.5, None)])
    store.series.upsert_points(
        "p2.wave.phase", "BTC", [Point(T0 + HOUR_MS, T0 + HOUR_MS, None, "none")]
    )


def event(index: int, *, version: str = "s2") -> OutcomeEvent:
    return OutcomeEvent(
        f"{index:016x}", "box_breakout", version, "structure", 1, "alert",
        T0 + index * HOUR_MS, 30_000.0 + index, "replay",
    )  # fmt: skip


EVENTS = (event(1), event(2))
PIVOTS = (
    PivotLine("small", "high", 31_000.0, T0, T0 + 8 * HOUR_MS),
    PivotLine("mid", "low", 29_000.0, T0, T0 + 2 * DAY_MS),
)
METRICS = (
    MetricLine("p2.div.active_dir", Point(T0 + HOUR_MS, T0 + HOUR_MS, -1.0, None)),
    MetricLine("p2.wave.phase", Point(T0 + HOUR_MS, T0 + HOUR_MS, None, "forming")),
)


@dataclass(frozen=True)
class Products:
    """长回放产物的三组行。"""

    events: Sequence[str] = tuple(encode_event(e) for e in EVENTS)
    metrics: Sequence[str] = tuple(encode_metric(m) for m in METRICS)
    pivots: Sequence[str] = tuple(encode_pivot(p) for p in PIVOTS)


def write_products(
    directory: Path, products: Products | None = None, *, symbol: str = "BTC"
) -> ReplaySummary:
    """写出一个完整的长回放产物目录。"""
    chosen = products or Products()
    directory.mkdir(parents=True, exist_ok=True)
    groups = {
        EVENTS_FILE: chosen.events, METRICS_FILE: chosen.metrics, PIVOTS_FILE: chosen.pivots,
    }  # fmt: skip
    for name, lines in groups.items():
        text = "".join(f"{line}\n" for line in lines)
        (directory / name).write_text(text, encoding="utf-8")
    summary = ReplaySummary(
        format=EXCHANGE_FORMAT, symbol=symbol, data_hash="h", from_ms=T0, to_ms=T0 + DAY_MS,
        step_min=15, steps=97, rule_versions={"structure": "r1", "sentinels": "s2"},
        skipped_rules=(RuleGap(rule_id="liq_burst", reason="没有强平历史"),),
        partly_skipped_rules=(), limits=(), events={}, pivots={}, metrics={},
        files={
            name: ProductFile(rows=len(lines), checksum=lines_checksum(lines))
            for name, lines in groups.items()
        },
    )  # fmt: skip
    (directory / SUMMARY_FILE).write_text(dump_note(summary), encoding="utf-8")
    return summary


def panel_line(
    factor_id: str, ts_ms: int, raw: float | None, *, origin: Origin = "live",
    version: int = 1, factor_set: str = "factors-v1", symbol: str = "BTC",
) -> PanelLine:  # fmt: skip
    value = FactorValue(
        factor_id=factor_id, version=version, ts_ms=ts_ms, official=is_official(ts_ms), raw=raw,
        cat=None, norm=None if raw is None else 0.5, coverage=None if raw is None else 1.0,
        baseline_n=0 if raw is None else 90, seed_share=0.0,
        reason="no_data" if raw is None else None, as_of_ms=None if raw is None else ts_ms,
    )  # fmt: skip
    return PanelLine(symbol, factor_set, origin, value)


def write_panel(path: Path, lines: Sequence[PanelLine], *, meta: bool = True) -> None:
    encoded = [encode_panel_line(line) for line in lines]
    path.write_text("".join(f"{line}\n" for line in encoded), encoding="utf-8")
    if not meta:
        return
    note = PanelFileMeta(
        format=EXCHANGE_FORMAT, rows=len(encoded), checksum=lines_checksum(encoded),
        first_ms=lines[0].value.ts_ms if lines else None,
        last_ms=lines[-1].value.ts_ms if lines else None, created_ms=NOW,
    )  # fmt: skip
    path.with_name(panel_meta_name(path.name)).write_text(dump_note(note), encoding="utf-8")
