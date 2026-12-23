"""规则 `spot_cvd_extreme`：现货主动净量相对同时段基线极端（P2 规格 4.3）。"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

from market.domain_p2 import BarAgg
from market.sentinel.rules._shared import HOUR_MS, fmt_qty, fmt_z
from market.sentinel.rules._windows import BarWindow, same_slot_windows, trailing_window
from market.sentinel.texts import ACCUMULATING, fmt_hours
from market.sentinel.types import SERIES_PERP_4H, SERIES_SPOT_4H, Candidate, RuleCfg, Snapshot

__all__ = ["spot_cvd_extreme"]

RULE_ID = "spot_cvd_extreme"


@dataclass(frozen=True, slots=True)
class _Flow:
    """一个序列在窗口内的主动净量与它的同时段 z 值。

    Attributes:
        net: 窗口内主动净买入（标的币数量）。
        z: 相对同时段基线的 z 值；基线天数不足或基线无波动为 None。
        days: 基线里有买卖量的天数。
    """

    net: float
    z: float | None
    days: int


def _net(window: BarWindow) -> float | None:
    """窗口内主动净量之和；任何一根缺买卖量为 None。"""
    parts: list[float] = []
    for bar in window:
        net = bar.net_base
        if net is None:
            return None
        parts.append(net)
    return math.fsum(parts)


def _z(value: float, base: Sequence[float], min_days: float) -> float | None:
    """`value` 相对 `base` 的 z 值（总体标准差，与基差 z 同口径）；样本不足或无波动为 None。"""
    if not base or len(base) < min_days:
        return None
    mean = math.fsum(base) / len(base)
    std = math.sqrt(math.fsum((item - mean) ** 2 for item in base) / len(base))
    if std <= 0:
        return None
    return (value - mean) / std


def _flow(bars: Sequence[BarAgg], window: BarWindow, rule_cfg: RuleCfg) -> _Flow | None:
    """窗口净量与同时段 z；窗口本身缺买卖量返回 None。基线里缺买卖量的那天不计。"""
    net = _net(window)
    if net is None:
        return None
    slots = same_slot_windows(bars, window, int(rule_cfg.param("base_days")))
    base = [item for item in (_net(chunk) for chunk in slots) if item is not None]
    return _Flow(net, _z(net, base, rule_cfg.param("min_base_days")), len(base))


def _perp_flow(snapshot: Snapshot, spot: BarWindow, rule_cfg: RuleCfg) -> _Flow | None:
    """与现货窗口同一时段的永续净量与 z；永续条没到齐或不是同一时段为 None。"""
    bars = snapshot.bars.get(SERIES_PERP_4H, ())
    window_ms = spot[-1].close_ms - spot[0].open_ms
    window = trailing_window(bars, window_ms, snapshot.ts_ms)
    if window is None or window[0].open_ms != spot[0].open_ms:
        return None
    return _flow(bars, window, rule_cfg)


def _candidate(
    spot: _Flow, z: float, perp: _Flow | None, window: BarWindow,
    snapshot: Snapshot, rule_cfg: RuleCfg,
) -> Candidate:  # fmt: skip
    buying = z > 0
    span = fmt_hours(rule_cfg.param("window_h"))
    days = f"{rule_cfg.param('base_days'):.0f}"
    perp_net = ACCUMULATING if perp is None else fmt_qty(perp.net, snapshot.symbol)
    perp_z = ACCUMULATING if perp is None or perp.z is None else fmt_z(perp.z)
    return Candidate(
        rule_id=RULE_ID,
        dir=1 if buying else -1,
        severity=rule_cfg.severity,
        title=f"现货主动{'买盘' if buying else '卖盘'}达到极端",
        lines=(
            f"最近 {span}现货主动净量 {fmt_qty(spot.net, snapshot.symbol)}，"
            f"相对近 {days} 日同时段 z 值 {fmt_z(z)}",
            f"同时段永续主动净量 {perp_net}，z 值 {perp_z}；关注两边是否同向",
        ),
        kv=(
            ("窗口", span),
            ("现货主动净量", fmt_qty(spot.net, snapshot.symbol)),
            ("现货 z 值", fmt_z(z)),
            ("永续主动净量", perp_net),
            ("永续 z 值", perp_z),
            ("触发线", f"|z| ≥ {rule_cfg.param('abs_z'):.2f}"),
            ("基线", f"近 {days} 日同一 UTC 时段，有效 {spot.days} 天"),
        ),
        dedup_key=f"{RULE_ID}:{'buy' if buying else 'sell'}:{window[-1].open_ms}",
        price=snapshot.price,
    )


def spot_cvd_extreme(
    snapshot: Snapshot, prev_snapshot: Snapshot | None, rule_cfg: RuleCfg
) -> list[Candidate]:
    """现货主动净量极端：最近一根已收盘 4H 条（`bars[SERIES_SPOT_4H]`）的主动净量，相对近
    `base_days` 日**同窗口**（同一 UTC 时段的 4H 条）的 z 值绝对值 ≥ `abs_z`。

    窗口 = 最近 `window_h` 小时（须是 4 小时的整数倍，缺条不判）；z 用总体标准差，基线里有买卖量
    的天数不足 `min_base_days` 或基线无波动不判。该条收盘已满一根条的长度而新条没来时不再报。
    要点行对照同一时段的永续 z（`bars[SERIES_PERP_4H]`，算不出写「积累中」）；不依赖上一轮快照。
    dedup_key：`spot_cvd_extreme:{buy|sell}:{该 4H 条 open_ms}`（`dedup_s` 须不小于窗口长度）。
    """
    bars = snapshot.bars.get(SERIES_SPOT_4H, ())
    window = trailing_window(bars, round(rule_cfg.param("window_h") * HOUR_MS), snapshot.ts_ms)
    if window is None:
        return []
    spot = _flow(bars, window, rule_cfg)
    if spot is None or spot.z is None or abs(spot.z) < rule_cfg.param("abs_z"):
        return []
    perp = _perp_flow(snapshot, window, rule_cfg)
    return [_candidate(spot, spot.z, perp, window, snapshot, rule_cfg)]
