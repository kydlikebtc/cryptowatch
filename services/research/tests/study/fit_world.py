"""定权端到端测试的世界：两年半的随机游走行情，加一份答案已知的完整面板。

`SIGNALS` 里的因子由未来 24 小时收益加噪声生成，方向与先验一致（`O_dvol_pct` 先验为 0，取正）；
`BACKWARDS` 同样有预测力，但方向与先验相反；其余 A 级因子是与收益无关的噪声，别的因子一律没有数据。
"""

from __future__ import annotations

import math
import random
from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path

from quant.factors.panel import PanelRow
from quant.factors.spec import load_factor_set
from quant.series import DAY_MS, Bar
from research.reader import aggregate
from research.storage.engine import open_store
from research.storage.panels import PanelMeta
from research.study.splits import split_holdout

from ..panel_world import STEP, random_walk
from .synthetic import autoregressive, rows_of, squash

FACTORS = load_factor_set()
SPECS = FACTORS.by_id()
CORE = tuple(spec.id for spec in FACTORS.factors if spec.history_class == "A")
SIGNALS = ("F_zspot_24h", "F_cb_premium", "P_basis_z30", "P_funding_8h", "O_dvol_pct",
           "S_ma55_dist", "S_mom_24h")  # fmt: skip
BACKWARDS = "S_mom_7d"
T0 = 1_640_995_200_000
"""2022-01-01 00:00 UTC。"""
DAYS = 930
END = T0 + DAYS * DAY_MS
SPLIT = split_holdout(T0, END)
PANEL_ID, DATA_HASH = "p-fit", "b" * 64
VERSION = "scorer_v9_0"


def market(seed: int = 11, days: int = DAYS) -> list[Bar]:
    """`T0` 前 60 天起（均线预热用）到面板结束之后 5 天。"""
    start = T0 - 60 * DAY_MS
    return random_walk(random.Random(seed), days + 65, start_ms=start)  # noqa: S311


def _day_returns(bars: Sequence[Bar], cells: int) -> list[float]:
    """每格之后 24 小时的收益，换算成标准差的倍数。"""
    opens = {bar.open_ms: bar.open for bar in bars}
    rets = [math.log(opens[T0 + (i + 6) * STEP] / opens[T0 + i * STEP]) for i in range(cells)]
    scale = math.sqrt(sum(ret * ret for ret in rets) / cells)
    return [ret / scale for ret in rets]


def direction(factor_id: str) -> int:
    """埋进去的真实方向；噪声为 0。先验方向为 0 的信号取正。"""
    prior = SPECS[factor_id].prior_sign
    if factor_id == BACKWARDS:
        return -prior
    return (prior or 1) if factor_id in SIGNALS else 0


def panel(
    bars: Sequence[Bar], *, strength: float = 0.4, seed: int = 12, days: int = DAYS
) -> list[PanelRow]:
    """完整面板；`strength=0` 时所有因子都是噪声。"""
    rng, cells = random.Random(seed), days * DAY_MS // STEP + 1  # noqa: S311
    future = _day_returns(bars, cells)
    columns: Mapping[str, Sequence[float | None]] = {
        spec.id: squash([
            strength * direction(spec.id) * z + noise
            for z, noise in zip(future, autoregressive(rng, cells, 0.4), strict=True)
        ]) if spec.id in CORE else [None] * cells
        for spec in FACTORS.factors
    }  # fmt: skip
    version = FACTORS.factor_set_version
    return [replace(row, factor_set_version=version) for row in rows_of(columns, T0)]


def flipped_holdout(rows: Sequence[PanelRow]) -> list[PanelRow]:
    """留出集里的因子值全换成极端假数据。"""
    return [
        row if row.ts_ms < SPLIT.holdout_from_ms
        else replace(row, values=tuple(replace(v, raw=1.0, norm=1.0, reason=None)
                                       for v in row.values))
        for row in rows
    ]  # fmt: skip


def build_file(path: Path, bars: Sequence[Bar], rows: Sequence[PanelRow]) -> Path:
    """在 `path` 建一个研究库文件；面板的起止取自 `rows`。"""
    store = open_store(f"sqlite:///{path}")
    store.series.upsert_bars("binance", "perp", "BTC", "15m", bars)
    hourly = aggregate(bars, "1h", bars[-1].close_ms)
    store.series.upsert_bars("binance", "perp", "BTC", "1h", hourly)
    end = rows[-1].ts_ms
    store.panels.save_meta(PanelMeta(
        PANEL_ID, "BTC", "seed", FACTORS.factor_set_version, DATA_HASH, T0, end, end
    ))  # fmt: skip
    store.panels.save_rows(PANEL_ID, rows)
    store.close()
    return path
