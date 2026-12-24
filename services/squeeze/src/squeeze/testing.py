"""测试替身与数据构造器：不连网的 `FakeCollector` 与行情 / K 线工厂。

供本包与集成测试使用；生产代码不依赖本模块。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from squeeze.domain import DeepRow, Exchange, Kline, MarketRow, OiPoint, SourceHealth
from squeeze.storage import SqueezeRepo, StageSpell

__all__ = [
    "FakeCollector",
    "inst_id_for",
    "make_daily",
    "make_klines",
    "make_market",
    "make_oi_hist",
    "mark_observed",
]

HOUR_MS = 3_600_000
DAY_MS = 24 * HOUR_MS
M15_MS = 900_000


def inst_id_for(exchange: Exchange, sym: str) -> str:
    """按两所的命名习惯拼合约标识。"""
    return f"{sym}USDT" if exchange == "binance" else f"{sym}-USDT-SWAP"


def make_market(
    exchange: Exchange = "binance",
    sym: str = "AAA",
    *,
    price: float = 1.0,
    chg_24h_pct: float = 0.0,
    vol_24h_usd: float = 50_000_000.0,
    funding_pct: float | None = None,
    mark_price: float | None = None,
    index_price: float | None = None,
) -> MarketRow:
    return MarketRow(
        exchange=exchange,
        sym=sym,
        inst_id=inst_id_for(exchange, sym),
        price=price,
        chg_24h_pct=chg_24h_pct,
        vol_24h_usd=vol_24h_usd,
        funding_pct=funding_pct,
        mark_price=mark_price,
        index_price=index_price,
    )


def make_oi_hist(
    end_ms: int, usd_48h_ago: float, usd_24h_ago: float, usd_now: float
) -> tuple[OiPoint, ...]:
    """49 个逐小时采样点：48h 前 → 24h 前 → 现在，两段各自线性变化。"""
    points: list[OiPoint] = []
    for i in range(49):
        if i <= 24:
            value = usd_48h_ago + (usd_24h_ago - usd_48h_ago) * i / 24
        else:
            value = usd_24h_ago + (usd_now - usd_24h_ago) * (i - 24) / 24
        points.append(OiPoint(ts_ms=end_ms - (48 - i) * HOUR_MS, oi_usd=value))
    return tuple(points)


def make_klines(
    first_open_ms: int, closes: Sequence[float], *, step_ms: int = M15_MS, wick_pct: float = 0.0
) -> tuple[Kline, ...]:
    """连续 K 线：每根的开盘价是上一根的收盘价（首根开盘 = 首个收盘），影线按 `wick_pct` 外扩。"""
    klines: list[Kline] = []
    prev = closes[0] if closes else 0.0
    for i, close in enumerate(closes):
        high = max(prev, close) * (1 + wick_pct / 100)
        low = min(prev, close) * (1 - wick_pct / 100)
        klines.append(
            Kline(open_ms=first_open_ms + i * step_ms, open=prev, high=high, low=low, close=close)
        )
        prev = close
    return tuple(klines)


def make_daily(last_close_ms: int, closes: Sequence[float]) -> tuple[Kline, ...]:
    """已收盘日线，最后一根在 `last_close_ms` 收盘。"""
    first_open = last_close_ms - len(closes) * DAY_MS
    return make_klines(first_open, closes, step_ms=DAY_MS)


@dataclass
class FakeCollector:
    """实现 `ExchangeCollector` 协议的内存替身；`fail` 里列出的方法名调用时抛异常。"""

    name: str
    universe: Sequence[MarketRow] = ()
    spot_bases: frozenset[str] = frozenset()
    deep: Sequence[DeepRow] = ()
    klines: Mapping[str, Sequence[Kline]] = field(default_factory=dict)
    fail: frozenset[str] = frozenset()
    ok: bool = True
    calls: list[tuple[str, object]] = field(default_factory=list)

    def _enter(self, method: str, arg: object = None) -> None:
        self.calls.append((method, arg))
        if method in self.fail:
            raise RuntimeError(f"{self.name} {method} 模拟失败")

    async def fetch_universe(self) -> list[MarketRow]:
        self._enter("fetch_universe")
        return list(self.universe)

    async def fetch_spot_bases(self) -> frozenset[str]:
        self._enter("fetch_spot_bases")
        return self.spot_bases

    async def fetch_deep(self, inst_ids: Sequence[str]) -> list[DeepRow]:
        self._enter("fetch_deep", tuple(inst_ids))
        wanted = set(inst_ids)
        return [row for row in self.deep if row.inst_id in wanted]

    async def fetch_klines_15m(self, inst_id: str, start_ms: int, end_ms: int) -> list[Kline]:
        self._enter("fetch_klines_15m", (inst_id, start_ms, end_ms))
        return [k for k in self.klines.get(inst_id, ()) if start_ms <= k.open_ms < end_ms]

    def health(self) -> SourceHealth:
        return SourceHealth(
            source=f"{self.name}.rest",
            ok=self.ok,
            last_ok_ms=1 if self.ok else None,
            latency_ms=5 if self.ok else None,
            error=None if self.ok else "模拟故障",
        )


def mark_observed(
    repo: SqueezeRepo, at_ms: int, *, exchanges: Sequence[Exchange] = ("binance", "okx")
) -> None:
    """让这些交易所看起来在 `at_ms` 扫过一轮：之后不久的那一轮里，新出现的阶段才算「进入」。"""
    repo.save_stage_spells(
        [
            StageSpell(
                exchange=exchange,
                inst_id=inst_id_for(exchange, "SEEN"),
                stage_code="WATCH",
                entered_ms=None,
                last_seen_ms=at_ms,
            )
            for exchange in exchanges
        ]
    )


# ---------------------------------------------------------------- 端到端场景

_SCENARIO_DAILY = (*([0.5] * 20), 0.7, 1.0, 1.3, 1.2, 1.1, 1.0, 1.0, 1.0, 1.0, 1.0)


def _hot_deep(exchange: Exchange, now_ms: int) -> DeepRow:
    return DeepRow(
        exchange=exchange,
        inst_id=inst_id_for(exchange, "HOT"),
        oi_usd=15e6,
        oi_hist=make_oi_hist(now_ms, 7e6, 10e6, 15e6),
        fr_int_h=4,
        top_ls=1.8,
        glb_ls=0.9,
        taker_bs=1.1,
        klines_1d=make_daily(now_ms - now_ms % DAY_MS, _SCENARIO_DAILY),
    )


def make_scenario(now_ms: int) -> tuple[FakeCollector, FakeCollector]:
    """一组固定的两所行情。

    HOT 两所满分潜伏（双所）、PUMP 暴拉、MID 平庸、LOST 深扫缺失、DULL 没量。
    """
    hot = {"chg_24h_pct": 5.0, "vol_24h_usd": 100e6, "mark_price": 0.995, "index_price": 1.0}
    binance = FakeCollector(
        name="binance",
        universe=(
            make_market("binance", "HOT", funding_pct=-0.06, **hot),
            make_market("binance", "PUMP", chg_24h_pct=50.0, vol_24h_usd=30e6),
            make_market("binance", "MID", chg_24h_pct=9.0, vol_24h_usd=20e6),
            make_market("binance", "LOST", chg_24h_pct=20.0, vol_24h_usd=25e6),
            make_market("binance", "DULL", chg_24h_pct=30.0, vol_24h_usd=1e6),
        ),
        spot_bases=frozenset({"PUMP", "MID", "LOST", "DULL"}),
        deep=(
            _hot_deep("binance", now_ms),
            DeepRow(exchange="binance", inst_id="PUMPUSDT"),
            DeepRow(exchange="binance", inst_id="MIDUSDT"),
        ),
    )
    okx = FakeCollector(
        name="okx",
        universe=(make_market("okx", "HOT", funding_pct=-0.03, **hot),),
        deep=(_hot_deep("okx", now_ms),),
    )
    return binance, okx
