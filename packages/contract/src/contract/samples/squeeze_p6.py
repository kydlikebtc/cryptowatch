"""squeeze-1.2 新增字段的样例：缺输入的因子、两所价差、同期基准与相对基准的差（数字虚构）。"""

from __future__ import annotations

from typing import Final

from contract.base import StageCode
from contract.rules import SqueezeRules
from contract.samples.chain_path import MINUTES, path_bars
from contract.samples.data import CandidateSeed, SignalSeed
from contract.sentinel_stats import SAMPLE_MIN_N
from contract.squeeze import FACTOR_IDS, FactorId, SignalRow, StageEdge, StagePerf

_PCT: Final = 100.0
_LONG_PERIOD_D: Final = 90
_PEERS_BETA: Final = 1.6
"""样例里同所等权收益相对 BTC 的倍数；另加一点随窗口变长的拖累。"""
_PEERS_DRAG_PER_DAY: Final = -0.35
_LONG_BENCH: Final = {4: (0.06, -0.11), 24: (0.31, -0.64), 48: (0.57, -1.18), 72: (0.82, -1.73)}
"""长周期里两种基准在各窗口的平均收益：(BTC, 同所等权)。"""
_LONG_MISSING: Final[dict[StageCode, int]] = {
    "PUMPING": 1, "IGNITE": 4, "STEALTH": 9, "WASHOUT": 2, "WATCH": 0,
}  # fmt: skip
"""长周期里已回填、但有一种基准没取到的信号数。"""


def price_diff_pct(binance: float, okx: float) -> float:
    """(OKX 价 ÷ 币安价 − 1) × 100；样例里没有带倍数前缀的合约，不用换算。"""
    return round((okx / binance - 1) * _PCT, 4)


def can_pair(price: float, other: float, rules: SqueezeRules) -> bool:
    """两所价格够不够近。以较低的一方为分母，所以与谁在前无关；样例里没有落在阈值附近的。"""
    limit = rules.dual.max_price_diff_pct
    low, high = sorted((price, other))
    return limit is None or price_diff_pct(low, high) <= limit


def missing_factors(seed: CandidateSeed) -> tuple[FactorId, ...]:
    """有输入缺失的因子：缺一项就列，缺的那一项按 0 分计，这个因子的分就可能偏低。"""
    inputs: dict[FactorId, tuple[float | None, ...]] = {
        "f1": (seed.fr_int_h,),
        "f2": (seed.oi_m,),
        "f3": (seed.doi_24h_pct, seed.doi_48h_pct),
        "f4": (seed.funding_pct, seed.basis_pct),
        "f5": (seed.top_ls, seed.glb_ls),
        "f6": (seed.max_3d_30d_pct, seed.dd_7d_pct),
    }
    return tuple(f for f in FACTOR_IDS if any(v is None for v in inputs[f]))


def bench_returns(seed: SignalSeed, window_h: int) -> tuple[float | None, float | None]:
    """一个窗口的（BTC 收益, 同所等权收益）。BTC 的由样例行情算出，等权收益按它推。"""
    if seed.bench == "none":
        return None, None
    bars = path_bars()
    start = MINUTES - seed.age_min
    btc = (bars[start + window_h * 60 - 1].close / bars[start].open - 1) * _PCT
    if seed.bench == "btc":
        return round(btc, 2), None
    return round(btc, 2), round(btc * _PEERS_BETA + _PEERS_DRAG_PER_DAY * window_h / 24, 2)


def _short_edge(row: StagePerf, signals: tuple[SignalRow, ...], window_h: int) -> StageEdge:
    """短周期：样本由样例信号直接数出，都不足下限，所以差值全为 null。"""
    done = [getattr(s.outcomes, f"h{window_h}") for s in signals if s.stage_code == row.stage_code]
    both = [o for o in done if o and o.btc_ret_pct is not None and o.peers_ret_pct is not None]
    return StageEdge(window_h=window_h, n=len(both), vs_btc_pct=None, vs_peers_pct=None)


def _long_edges(row: StagePerf) -> tuple[StageEdge, ...]:
    edges: list[StageEdge] = []
    for cell in row.by_window:
        n = max(0, cell.filled - _LONG_MISSING[row.stage_code])
        avg = cell.avg_ret_pct if n >= SAMPLE_MIN_N else None
        btc, peers = _LONG_BENCH[cell.window_h]
        edges.append(
            StageEdge(
                window_h=cell.window_h,
                n=n,
                vs_btc_pct=None if avg is None else round(avg - btc, 2),
                vs_peers_pct=None if avg is None else round(avg - peers, 2),
            )
        )
    return tuple(edges)


def with_edges(
    rows: tuple[StagePerf, ...], signals: tuple[SignalRow, ...]
) -> tuple[StagePerf, ...]:
    """给每行补上相对两种基准的差，窗口与 `by_window` 一一对应。"""
    return tuple(
        StagePerf(
            stage_code=row.stage_code,
            period_d=row.period_d,
            rule_version=row.rule_version,
            n=row.n,
            by_window=row.by_window,
            edges=_long_edges(row)
            if row.period_d == _LONG_PERIOD_D
            else tuple(_short_edge(row, signals, cell.window_h) for cell in row.by_window),
        )
        for row in rows
    )
