"""用真实计算器测 `p2.*` 序列时共用的行情：几天起伏的价格，各场所 K 线与 OI 都齐。"""

from __future__ import annotations

import math
from collections.abc import Callable
from functools import partial

from sqlalchemy import Connection

from market.domain import Bar1m, MarketKind, OiSnap, Venue
from market.p4.reader import MarketReader, ReaderParams
from market.p4.storage import P4Store
from market.storage.repo import MarketRepo
from quant.factors.metrics import METRICS
from quant.series import Point

from .helpers import DAY, HOUR, MIN, SYMBOL, T0

SERIES: tuple[tuple[Venue, MarketKind], ...] = (
    ("binance", "perp"), ("binance", "spot"), ("bybit", "perp"), ("okx", "perp"),
)  # fmt: skip
PARAMS = ReaderParams(0.9, 5 * MIN, 6 * HOUR)
DAYS = 6
END = T0 + DAYS * DAY
Scale = Callable[[int], float]
"""分钟序号 → 价格与成交量要乘的倍数；用来篡改某一刻之后的行情。"""


def _same(_minute: int) -> float:
    return 1.0


def wave_bars(
    venue: Venue, market: MarketKind, scale: Scale = _same, *, first: int = 0
) -> list[Bar1m]:
    """第 `first` 分钟（自 `T0` 起，可为负）到 `END + 5 分钟` 的 1m 条；各序列形状相同。"""

    def price(i: int) -> float:
        wave = 900 * math.sin(i / 700) + 320 * math.sin(i / 95) + 60 * math.sin(i / 23)
        return (97_000 + wave) * scale(i)

    out = []
    for i in range(first, DAYS * 1440 + 5):
        opened, closed = price(i), price(i + 1)
        vol, share = (20 + 6 * math.sin(i / 310)) * scale(i), 0.6 if closed >= opened else 0.4
        out.append(
            Bar1m(venue, market, SYMBOL, T0 + i * MIN, opened, max(opened, closed) + 4,
                  min(opened, closed) - 4, closed, vol, vol * share, vol * (1 - share))
        )  # fmt: skip
    return out


def seed_waves(repo: MarketRepo, scale: Scale = _same, *, first: int = 0) -> None:
    """写入四条 K 线序列（`first` 见 `wave_bars`）与三所每 5 分钟一个的 OI（自 `T0` 起）。"""
    for venue, market in SERIES:
        repo.upsert_bars_1m(wave_bars(venue, market, scale, first=first))
    snaps = [
        OiSnap(venue, SYMBOL, T0 + i * 5 * MIN, (50_000 + i) * scale(i * 5), 1.0)
        for venue in ("binance", "bybit", "okx") for i in range(DAYS * 288 + 1)
    ]  # fmt: skip
    repo.insert_oi(snaps)


def clear_p4(repo: MarketRepo) -> None:
    """清掉序列点、面板与游标：换一次重来。"""
    for sql in (
        "DELETE FROM p4_metric_points",
        "DELETE FROM p4_factor_values",
        "DELETE FROM p4_kv WHERE key != 'schema_version'",
    ):
        repo._db.write("test", partial(Connection.exec_driver_sql, statement=sql))


def p2_points(store: P4Store) -> dict[str, tuple[Point, ...]]:
    """库里全部 `p2.*` 点；没有点的序列不列。"""
    names = [spec.name for spec in METRICS if spec.name.startswith("p2.")]
    return {name: found for name in names if (found := store.points(name, 0, 2**60))}


def reader(repo: MarketRepo, store: P4Store, now_ms: int) -> MarketReader:
    return MarketReader(repo, store, SYMBOL, now_ms, PARAMS)
