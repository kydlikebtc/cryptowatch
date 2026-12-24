"""波段助推因子的计算（P2 规格 3.3）：`wave.build_boosters` 的实现。纯函数，自定基线。

共同口径：
- 输入都是已收盘的 1H 聚合条；只用收盘时刻不晚于 `now_ms` 的条（之后的条一律无视）。
- 窗口右端取「最后一根已收盘 1H 条的收盘时刻」。它最多允许比当前整点落后一根（刚过整点、
  上一小时还没聚合出来的那一两分钟）；落后更多说明数据断了，该因子不可用，不拿旧窗口冒充。
- 小时格：窗口按小时切格，没有条（或条里缺买卖量）的格算缺。一个窗口里有值的格占比低于
  K 线聚合的覆盖度下限（`bars.min_coverage`）就不采用；采用的窗口只对现存的格求和，不放大。
- 取数范围是窗口右端之前的 `base_days + 1` 天（`BoosterInputs` 约定的覆盖范围）。
- z 值：当前窗口之和相对「每小时滚动一次的同长度窗口之和」的均值与总体标准差。基线窗口须完全
  落在取数范围内、且不含当前窗口自己（24h 窗口的基线正好是收尾时刻落在近 `base_days` 天里的
  那些；7d 窗口受取数范围所限少一些）。可用的基线窗口少于 `min_base_days × 24` 个（基线跨度
  不足 `min_base_days` 天）或标准差为 0 时不可用。
- 成交量倍数：三所里有数据且水位不落后的场所逐小时相加（某小时任一参与场所缺数据，这一格算缺），
  近 24 小时的每小时均量 ÷ 此前 `base_days` 天（不含这 24 小时）的每小时均量——格子齐全时就
  等于「24h 成交量 ÷ 日均量」；基线里有值的格少于 `min_base_days × 24` 个时不可用。
  实际参与的场所不足三所时在解读里写明。
- DVOL 分位：把近 `dvol_days` 天（左端按整点截）的历史点按 UTC 日取每日最后一个值，当前值在
  这些日收盘值里的百分位排名（低于它的个数 + 等于它的个数的一半）÷ 总数 × 100。
- 解读一律是带数字的陈述句，只看正负，不另设档位阈值。
"""

from __future__ import annotations

import statistics
from collections.abc import Callable, Mapping, Sequence
from typing import Final

from common.logging import get_logger
from contract import BOOSTER_IDS, Booster, BoosterId
from market.calc._lookup import HOUR_MS, PCT
from market.calc.types_p2 import BoosterInputs
from market.domain_p2 import BarAgg
from market.rules.structure_model import BoosterRules, StructureRules

__all__ = ["build", "placeholder"]

_log = get_logger(__name__)

_DAY_H: Final = 24
_WEEK_H: Final = 7 * _DAY_H
_DAY_MS: Final = _DAY_H * HOUR_MS
_MAX_LAG_BARS: Final = 1

Reading = tuple[float | None, str]
"""(值, 解读)；值为 None 表示不可用，解读即原因。"""


def _check_hourly(bars: Sequence[BarAgg]) -> None:
    if any(bar.timeframe != "1h" for bar in bars):
        frames = sorted({bar.timeframe for bar in bars})
        raise ValueError(f"助推因子只接受 1h 聚合条，收到: {frames}")


def _slots(cfg: BoosterRules) -> int:
    """取数范围的小时格数：`base_days + 1` 天。"""
    return round((cfg.base_days + 1) * _DAY_H)


def _min_base(cfg: BoosterRules) -> int:
    """基线至少要有的小时样本数：`min_base_days` 天。"""
    return round(cfg.min_base_days * _DAY_H)


def _anchor(bars: Sequence[BarAgg], now_ms: int) -> int | None:
    """窗口右端：最后一根已收盘条的收盘时刻；没有，或比当前整点落后超过一根时为 None。"""
    boundary = now_ms // HOUR_MS * HOUR_MS
    for bar in reversed(bars):
        if bar.close_ms <= now_ms:
            lag_ms = boundary - bar.close_ms
            return bar.close_ms if lag_ms <= _MAX_LAG_BARS * HOUR_MS else None
    return None


def _grid(
    bars: Sequence[BarAgg], end_ms: int, slots: int, pick: Callable[[BarAgg], float | None]
) -> tuple[float | None, ...]:
    """`end_ms` 之前 `slots` 个小时格的取值，缺的格为 None；最后一格是 `[end_ms − 1h, end_ms)`。"""
    start_ms = end_ms - slots * HOUR_MS
    values: list[float | None] = [None] * slots
    for bar in bars:
        if start_ms <= bar.open_ms < end_ms:
            values[(bar.open_ms - start_ms) // HOUR_MS] = pick(bar)
    return tuple(values)


def _window_sums(
    values: Sequence[float | None], window: int, min_coverage: float
) -> list[float | None]:
    """以第 `window … len(values)` 格收尾的各滚动窗口之和；有值的格不足覆盖度的窗口为 None。"""
    totals = [0.0]
    counts = [0]
    for value in values:
        totals.append(totals[-1] + (value or 0.0))
        counts.append(counts[-1] + (value is not None))
    need = min_coverage * window
    return [
        totals[end] - totals[end - window] if counts[end] - counts[end - window] >= need else None
        for end in range(window, len(values) + 1)
    ]


def _flow_z(
    bars: Sequence[BarAgg], now_ms: int, window_h: int, rules: StructureRules
) -> float | None:
    """最近 `window_h` 小时主动净买量相对基线滚动窗口的 z；不可用为 None。"""
    cfg = rules.wave.boosters
    _check_hourly(bars)
    end_ms = _anchor(bars, now_ms)
    if end_ms is None:
        return None
    grid = _grid(bars, end_ms, _slots(cfg), lambda bar: bar.net_base)
    sums = _window_sums(grid, window_h, rules.bars.min_coverage)
    if not sums or sums[-1] is None:
        return None
    base = [total for total in sums[:-1] if total is not None]
    if len(base) < _min_base(cfg):
        return None
    std = statistics.pstdev(base)
    if std <= 0:
        return None
    return (sums[-1] - statistics.fmean(base)) / std


def _side(value: float, above: str, below: str, level: str) -> str:
    if value > 0:
        return above
    return below if value < 0 else level


def _perp_z(
    inputs: BoosterInputs, now_ms: int, window_h: int, span: str, rules: StructureRules
) -> Reading:
    cfg = rules.wave.boosters
    z = _flow_z(inputs.perp_bars, now_ms, window_h, rules)
    if z is None:
        return None, cfg.accumulating
    side = _side(z, "高于", "低于", "持平于")
    return z, (
        f"近 {span}永续主动净买入{side}近 {cfg.base_days:g} 日同长度窗口的均值，"
        f"相差 {abs(z):.2f} 个标准差"
    )


def _spot_minus_perp(inputs: BoosterInputs, now_ms: int, rules: StructureRules) -> Reading:
    z_spot = _flow_z(inputs.spot_bars, now_ms, _DAY_H, rules)
    z_perp = _flow_z(inputs.perp_bars, now_ms, _DAY_H, rules)
    if z_spot is None or z_perp is None:
        return None, rules.wave.boosters.accumulating
    gap = z_spot - z_perp
    side = _side(gap, "强于", "弱于", "相当于")
    return gap, f"现货净买 z 值 {z_spot:+.2f}，永续 {z_perp:+.2f}：现货买盘{side}永续"


def _dvol_pct(inputs: BoosterInputs, now_ms: int, cfg: BoosterRules) -> Reading:
    current = inputs.dvol
    if current is None or current.ts_ms > now_ms:
        return None, cfg.accumulating
    # 左端按整点截：整点后几分钟才算的那一轮，与整点算的是同一批历史点
    start_ms = now_ms // HOUR_MS * HOUR_MS - round(cfg.dvol_days * _DAY_MS)
    closes: dict[int, float] = {}
    for point in inputs.dvol_history:  # 升序：同一天里后面的点覆盖前面的
        if start_ms <= point.ts_ms <= now_ms:
            closes[point.ts_ms // _DAY_MS] = point.value
    if len(closes) < cfg.dvol_min_points:
        return None, cfg.accumulating
    below = sum(1 for value in closes.values() if value < current.value)
    equal = sum(1 for value in closes.values() if value == current.value)
    pct = (below + equal / 2) / len(closes) * PCT
    return pct, (
        f"当前 DVOL {current.value:.1f}，高于近 {cfg.dvol_days:g} 天里 {pct:.0f}% 的日收盘值"
    )


def _fresh_venues(
    volume_bars: Mapping[str, Sequence[BarAgg]], now_ms: int, cfg: BoosterRules
) -> dict[str, int]:
    """参与合成的场所 → 它的窗口右端（规则名单内、有数据、水位不落后）。"""
    out: dict[str, int] = {}
    for venue in cfg.volume_venues:
        bars = volume_bars.get(venue) or ()
        _check_hourly(bars)
        end_ms = _anchor(bars, now_ms)
        if end_ms is not None:
            out[venue] = end_ms
    return out


def _volume_ratio(inputs: BoosterInputs, now_ms: int, rules: StructureRules) -> Reading:
    cfg = rules.wave.boosters
    venues = _fresh_venues(inputs.volume_bars, now_ms, cfg)
    if not venues:
        return None, cfg.accumulating
    end_ms = min(venues.values())
    grids = [
        _grid(inputs.volume_bars[v], end_ms, _slots(cfg), lambda bar: bar.vol_base) for v in venues
    ]
    merged = [
        sum(v for v in column if v is not None) if all(v is not None for v in column) else None
        for column in zip(*grids, strict=True)
    ]
    recent = [v for v in merged[-_DAY_H:] if v is not None]
    base = [v for v in merged[:-_DAY_H] if v is not None]
    if len(recent) < rules.bars.min_coverage * _DAY_H or len(base) < _min_base(cfg):
        return None, cfg.accumulating
    base_mean = statistics.fmean(base)
    if base_mean <= 0:
        return None, cfg.accumulating
    ratio = statistics.fmean(recent) / base_mean
    partial = "" if len(venues) == len(cfg.volume_venues) else f"（仅 {'、'.join(venues)}）"
    return ratio, f"近 24 小时合成成交量是此前 {cfg.base_days:g} 日日均的 {ratio:.2f} 倍{partial}"


def placeholder(booster_id: BoosterId, cfg: BoosterRules) -> Booster:
    """某个因子的「不可用」占位：原因取规则里的 `unavailable`，没有就用「基线积累中」。"""
    reason = cfg.unavailable.get(booster_id, cfg.accumulating)
    return Booster(
        id=booster_id, label=cfg.labels[booster_id], value=None, available=False, reading=reason
    )


def build(inputs: BoosterInputs, now_ms: int, rules: StructureRules) -> tuple[Booster, ...]:
    """六个助推因子，顺序同 `contract.BOOSTER_IDS`（口径见模块文档）。

    Raises:
        ValueError: 输入里混进了不是 1h 周期的条（调用方的编程错误）。
    """
    cfg = rules.wave.boosters
    factors: dict[BoosterId, Callable[[], Reading]] = {
        "F_zperp_24h": lambda: _perp_z(inputs, now_ms, _DAY_H, "24 小时", rules),
        "F_zperp_7d": lambda: _perp_z(inputs, now_ms, _WEEK_H, "7 日", rules),
        "F_spot_perp24": lambda: _spot_minus_perp(inputs, now_ms, rules),
        "O_dvol_pct": lambda: _dvol_pct(inputs, now_ms, cfg),
        "V_mkt24h": lambda: _volume_ratio(inputs, now_ms, rules),
    }
    out: list[Booster] = []
    for booster_id in BOOSTER_IDS:
        compute = factors.get(booster_id)
        value, reading = (
            (None, "") if compute is None or booster_id in cfg.unavailable else compute()
        )
        if value is None:
            out.append(placeholder(booster_id, cfg))
            continue
        out.append(
            Booster(
                id=booster_id,
                label=cfg.labels[booster_id],
                value=value,
                available=True,
                reading=reading,
            )
        )
    _log.info(
        "boosters_built",
        now_ms=now_ms,
        values={b.id: b.value for b in out},
        unavailable=[b.id for b in out if not b.available],
        perp_bars=len(inputs.perp_bars),
        spot_bars=len(inputs.spot_bars),
        volume_venues=sorted(inputs.volume_bars),
        dvol_points=len(inputs.dvol_history),
    )
    return tuple(out)
