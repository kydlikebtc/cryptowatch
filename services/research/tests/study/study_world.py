"""端到端研究测试的共用世界：真实研究库里的一份随机游走行情与手工写入的面板。

面板里有两个「真信号」（取值由下一格的收益加噪声生成，相当于已知真相），其余全是噪声。
"""

from __future__ import annotations

import json
import math
import random
import shutil
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from common.clock import FixedClock
from quant.factors.panel import PanelRow
from quant.factors.spec import load_factor_set
from quant.series import DAY_MS, Bar
from research.commands import CommandContext
from research.config import Settings
from research.reader import aggregate
from research.storage.engine import ResearchStore, open_store
from research.storage.panels import PanelMeta

from ..panel_world import M15, STEP, random_walk
from .synthetic import autoregressive, rows_of, squash

FACTORS = load_factor_set()
NUMERIC = tuple(spec.id for spec in FACTORS.factors if not spec.categories)
UP, DOWN, TWIN, SPARSE = NUMERIC[0], NUMERIC[1], NUMERIC[2], NUMERIC[3]
"""真信号（正）、真信号（负）、UP 的近似复制品、几乎没有数据的因子。"""
NOISE = NUMERIC[4:12]
T0 = 1_672_531_200_000
"""2023-01-01 00:00 UTC。"""
DAYS = 420
END = T0 + DAYS * DAY_MS
PANEL_ID, DATA_HASH = "p-test", "a" * 64


def market(seed: int = 3, *, from_day: int = -60) -> list[Bar]:
    """`T0` 前 60 天起（均线预热用）到 `END` 之后 5 天的 15m 随机游走。"""
    start = T0 + from_day * DAY_MS
    return random_walk(random.Random(seed), DAYS - from_day + 5, start_ms=start)  # noqa: S311


def _next_returns(bars: Sequence[Bar], cells: int) -> list[float]:
    """每格之后 4 小时的收益，换算成标准差的倍数。"""
    opens = {bar.open_ms: bar.open for bar in bars}
    rets = [math.log(opens[T0 + (i + 1) * STEP] / opens[T0 + i * STEP]) for i in range(cells)]
    scale = math.sqrt(sum(ret * ret for ret in rets) / cells)
    return [ret / scale for ret in rets]


def panel(bars: Sequence[Bar], *, strength: float = 0.2, seed: int = 4) -> list[PanelRow]:
    """手工面板；没列出的因子不在里面。"""
    rng = random.Random(seed)  # noqa: S311
    cells = (END - T0) // STEP + 1
    future = _next_returns(bars, cells)
    up = [strength * z + rng.gauss(0, 1) for z in future]
    columns: dict[str, Sequence[float | None]] = {
        UP: squash(up),
        DOWN: squash([-strength * z + rng.gauss(0, 1) for z in future]),
        TWIN: squash([value + rng.gauss(0, 0.2) for value in up]),
        SPARSE: [0.1 * (i % 7) if i < 60 else None for i in range(cells)],
    }
    noise = {k: squash(autoregressive(rng, cells, 0.95 if i % 2 else 0.4))
             for i, k in enumerate(NOISE)}  # fmt: skip
    version = FACTORS.factor_set_version
    return [replace(row, factor_set_version=version) for row in rows_of(columns | noise, T0)]


def fill(store: ResearchStore, bars: Sequence[Bar], rows: Sequence[PanelRow]) -> None:
    """写进研究库。"""
    store.series.upsert_bars("binance", "perp", "BTC", "15m", bars)
    hourly = aggregate(bars, "1h", bars[-1].close_ms)
    store.series.upsert_bars("binance", "perp", "BTC", "1h", hourly)
    version = FACTORS.factor_set_version
    store.panels.save_meta(PanelMeta(PANEL_ID, "BTC", "seed", version, DATA_HASH, T0, END, END))
    store.panels.save_rows(PANEL_ID, rows)


def build_file(path: Path, bars: Sequence[Bar], rows: Sequence[PanelRow]) -> Path:
    """在 `path` 建一个研究库文件。"""
    store = open_store(f"sqlite:///{path}")
    fill(store, bars, rows)
    store.close()
    return path


def context(source: Path, folder: Path, now_ms: int = END + DAY_MS) -> CommandContext:
    """复制一份研究库，返回指向它的运行上下文。"""
    folder.mkdir(parents=True, exist_ok=True)
    copy = folder / "research.db"
    for name in (source, source.with_name(source.name + "-wal")):
        if name.exists():
            shutil.copy(name, copy.with_name(name.name.replace(source.name, copy.name)))
    settings = Settings(RESEARCH_DB_URL=f"sqlite:///{copy}", RESEARCH_DATA_DIR=folder / "out")
    return CommandContext(settings, FixedClock(now_ms))


def later(ctx: CommandContext, ms: int = 1000) -> CommandContext:
    """同一环境，时钟往后拨一点（运行标识精确到毫秒）。"""
    return CommandContext(ctx.settings, FixedClock(ctx.clock.now_ms() + ms))


def reports(ctx: CommandContext, kind: str) -> list[dict[str, Any]]:
    """该种类的全部报告，按运行先后。"""
    paths = sorted(ctx.settings.runs_dir.glob(f"{kind}-*/report.json"))
    return [json.loads(path.read_text(encoding="utf-8")) for path in paths]


def tampered(bars: Sequence[Bar], after_ms: int) -> list[Bar]:
    """`after_ms` 之后开盘的条全部换成极端假数据。"""
    return [
        bar if bar.open_ms < after_ms
        else Bar(bar.open_ms, bar.open_ms + M15, 1e6, 9e6, 1.0, 5e6 if i % 2 else 2.0, 1e9,
                 1e9, 0.0, 1.0)
        for i, bar in enumerate(bars)
    ]  # fmt: skip
