"""长回放测试的一段虚构行情：确定性的 1 分钟条，以及由它聚合、写成的研究库导出目录。

价格是固定种子的随机游走加一个慢摆动，几十天里 4H / 1H 上都会出现箱体、破位、拐点与背离——
这里跑的是**真实的**计算器与哨兵规则。只有币安带主动买卖量，与真实的长历史一致。
"""

from __future__ import annotations

import math
import random
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from market.calc._bars import aggregate_bars
from market.domain import Bar1m, BarHtf, DvolPoint, MarketKind, OiSnap, Venue
from quant.exchange import (
    EXCHANGE_FORMAT,
    MANIFEST_FILE,
    Manifest,
    SeriesFile,
    data_hash,
    dump_manifest,
    encode_bar,
    encode_point,
    lines_checksum,
)
from quant.series import DAY_MS, MINUTE_MS, Bar, Point

from .helpers import SYMBOL, T0

SeriesKey = tuple[Venue, MarketKind]
SERIES: tuple[SeriesKey, ...] = (
    ("binance", "perp"), ("binance", "spot"), ("bybit", "perp"), ("okx", "perp"),
)  # fmt: skip
START = T0 - 42 * DAY_MS
DAYS = 30
MINUTES_PER_DAY = 1440


@dataclass(frozen=True)
class World:
    """一段行情：1m 条、每小时的 OI（按场所）与 DVOL。"""

    minutes: Mapping[SeriesKey, tuple[Bar1m, ...]]
    oi: Mapping[Venue, tuple[Point, ...]]
    dvol: tuple[Point, ...]

    @property
    def first_ms(self) -> int:
        return self.minutes["binance", "perp"][0].open_ms

    @property
    def end_ms(self) -> int:
        return self.minutes["binance", "perp"][-1].open_ms + MINUTE_MS

    def cut(self, end_ms: int) -> World:
        """只保留 `end_ms` 之前可得的数据。"""
        return World(
            {k: tuple(b for b in v if b.open_ms < end_ms) for k, v in self.minutes.items()},
            {k: tuple(p for p in v if p.avail_ms <= end_ms) for k, v in self.oi.items()},
            tuple(p for p in self.dvol if p.avail_ms <= end_ms),
        )

    def poisoned(self, after_ms: int) -> World:
        """`after_ms` 之后全部换成极端假数据（价格翻近一倍、量放大百万倍、买卖量抹掉）。"""

        def poison(bar: Bar1m) -> Bar1m:
            if bar.open_ms < after_ms:
                return bar
            return replace(bar, open=bar.open * 1.8, high=bar.high * 2, low=bar.low * 1.5,
                           close=bar.close * 1.7, vol_base=bar.vol_base * 1e6, buy_base=None,
                           sell_base=None)  # fmt: skip

        def poison_point(point: Point) -> Point:
            return point if point.avail_ms <= after_ms else replace(point, value=1e9)

        return World(
            {k: tuple(map(poison, v)) for k, v in self.minutes.items()},
            {k: tuple(map(poison_point, v)) for k, v in self.oi.items()},
            tuple(map(poison_point, self.dvol)),
        )

    def without_minutes(self, start_ms: int, end_ms: int) -> World:
        """挖掉一段停机分钟（全部序列）。"""
        kept = {
            key: tuple(b for b in bars if not start_ms <= b.open_ms < end_ms)
            for key, bars in self.minutes.items()
        }
        return replace(self, minutes=kept)


def build_world(days: int = DAYS, *, seed: int = 11, start_ms: int = START) -> World:
    """造一段行情。"""
    rng = random.Random(seed)  # noqa: S311 - 只为造可复现的假行情
    level = 90_000.0
    made: dict[SeriesKey, list[Bar1m]] = {key: [] for key in SERIES}
    oi_level = 60_000.0
    oi: list[Point] = []
    dvol: list[Point] = []
    for minute in range(days * MINUTES_PER_DAY):
        open_ms = start_ms + minute * MINUTE_MS
        calm = 0.6 + 0.5 * math.sin(minute / 2900)
        opened, level = level, level * math.exp(rng.gauss(0, 0.0005 * calm))
        high = max(opened, level) * (1 + abs(rng.gauss(0, 0.0001)))
        low = min(opened, level) * (1 - abs(rng.gauss(0, 0.0001)))
        vol = 5.0 * (1 + abs(level - opened) / opened * 4_000) * (1 + rng.random())
        for index, (venue, market) in enumerate(SERIES):
            size = vol / (index + 1)
            buy = size * (0.5 + 0.3 * math.sin(minute / (400 + index))) if index < 2 else None
            made[venue, market].append(
                Bar1m(venue, market, SYMBOL, open_ms, opened, high, low, level, size, buy,
                      None if buy is None else size - buy)
            )  # fmt: skip
        if minute % 60 == 0:
            oi_level *= math.exp(rng.gauss(0, 0.004))
            oi.append(Point(open_ms, open_ms, oi_level, None))
            value = 50 + 8 * math.sin(minute / 9000)
            dvol.append(Point(open_ms, open_ms, value, None))
    return World({k: tuple(v) for k, v in made.items()}, {"bybit": tuple(oi)}, tuple(dvol))


def _entry(directory: Path, name: str, lines: Sequence[str], stamps: Sequence[int],
           **address: object) -> SeriesFile:  # fmt: skip
    (directory / name).write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")
    parts = {"venue": None, "market": None, "tf": None, "metric": None, **address}
    return SeriesFile.model_validate(
        {
            "file": name, "rows": len(lines), "checksum": lines_checksum(lines),
            "first_ms": stamps[0] if stamps else None, "last_ms": stamps[-1] if stamps else None,
            **parts,
        }
    )  # fmt: skip


def write_export(
    directory: Path, world: World, *, until_ms: int | None = None, dev_end_ms: int | None = None
) -> Manifest:
    """按研究库导出的样子写一个目录：币安 15m + 1h，其余场所只有 1h。

    `dev_end_ms` 是登记的开发区终点；不给就是带标记之前的旧导出。
    """
    directory.mkdir(parents=True, exist_ok=True)
    end_ms = until_ms or world.end_ms
    entries = []
    for (venue, market), minutes in world.minutes.items():
        for tf in ("15m", "1h") if venue == "binance" else ("1h",):
            folded = aggregate_bars(minutes, tf, until_ms=end_ms, min_coverage=0.01)
            bars = [
                Bar(b.open_ms, b.close_ms, b.open, b.high, b.low, b.close, b.vol_base, b.buy_base,
                    b.sell_base, 1.0)
                for b in folded
            ]  # fmt: skip
            name = f"bars.{venue}.{market}.{tf}.jsonl"
            entries.append(
                _entry(directory, name, [encode_bar(b) for b in bars], [b.open_ms for b in bars],
                       kind="bars", venue=venue, market=market, tf=tf)
            )  # fmt: skip
    points = {**{f"oi_base:{venue}": rows for venue, rows in world.oi.items()}, "dvol": world.dvol}
    points["funding_8h_pct:binance"] = (Point(START, START, 0.01, None),)  # 用不到，不该被读
    for metric, rows in points.items():
        entries.append(
            _entry(directory, f"points.{metric.replace(':', '.')}.jsonl",
                   [encode_point(p) for p in rows], [p.ts_ms for p in rows], kind="points",
                   metric=metric)
        )  # fmt: skip
    manifest = Manifest(
        format=EXCHANGE_FORMAT, symbol=SYMBOL, from_ms=world.first_ms - 1, to_ms=end_ms,
        data_hash=data_hash(entries), created_ms=T0, series=tuple(entries), dev_end_ms=dev_end_ms,
        past_dev_end=None if dev_end_ms is None else end_ms > dev_end_ms,
    )  # fmt: skip
    (directory / MANIFEST_FILE).write_text(dump_manifest(manifest), encoding="utf-8")
    return manifest


@dataclass(frozen=True)
class WorldStore:
    """行情库替身：只实现历史回放读的那几个方法，数据来自同一段 1m 条。"""

    world: World
    htf: Mapping[str, tuple[BarHtf, ...]] | None = None

    def bars_1m(self, venue: Venue, market: MarketKind, symbol: str, start_ms: int, end_ms: int
                ) -> tuple[Bar1m, ...]:  # fmt: skip
        rows = self.world.minutes.get((venue, market), ())
        return tuple(b for b in rows if start_ms <= b.open_ms < end_ms)

    def bar_1m_bounds(self, venue: Venue, market: MarketKind, symbol: str
                      ) -> tuple[int, int] | None:  # fmt: skip
        rows = self.world.minutes.get((venue, market), ())
        return (rows[0].open_ms, rows[-1].open_ms) if rows else None

    def bars_htf(self, venue: Venue, market: MarketKind, symbol: str, interval: str, limit: int
                 ) -> tuple[BarHtf, ...]:  # fmt: skip
        return (self.htf or {}).get(interval, ())[-limit:]

    def oi_snaps(self, venue: Venue, symbol: str, start_ms: int, end_ms: int
                 ) -> tuple[OiSnap, ...]:  # fmt: skip
        return tuple(
            OiSnap(venue, symbol, p.ts_ms, p.value or 0.0, 0.0)
            for p in self.world.oi.get(venue, ())
            if start_ms <= p.ts_ms < end_ms
        )

    def dvol_points(self, symbol: str, start_ms: int, end_ms: int) -> tuple[DvolPoint, ...]:
        return tuple(
            DvolPoint(symbol, p.ts_ms, p.value or 0.0)
            for p in self.world.dvol
            if start_ms <= p.ts_ms < end_ms
        )
