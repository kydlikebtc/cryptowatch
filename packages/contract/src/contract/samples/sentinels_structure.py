"""sentinels 样例里的结构与持仓类事件，内容取自 range / pivots 两个样例块与套单、背离的种子。"""

from __future__ import annotations

from contract.pivots import PivotContext
from contract.samples import sentinels_data as data
from contract.samples import structure_data as sd
from contract.samples import terminal_data as td
from contract.samples.sentinel_texts import (
    fmt_hours,
    fmt_m,
    fmt_mult,
    fmt_pct,
    fmt_qty,
    fmt_size,
    fmt_span,
    fmt_usd,
)
from contract.samples.sentinels_data import SentinelSeed
from contract.samples.structure_sample import ago_ms, build_pivots_block, build_range_block

_TRAP_VENUE_ID = "binance"
_BAR_4H_H = 4


def _breakout() -> SentinelSeed:
    block = build_range_block()
    brk, prev = block.range_1h.breakout, block.range_1h.prev_range
    if brk is None or prev is None or brk.vol_rel is None:  # pragma: no cover - 样例恒有
        raise ValueError("样例 1H 箱体应带破位信息")
    box, volume = fmt_span(prev.low, prev.high), fmt_mult(brk.vol_rel)
    return SentinelSeed(
        brk.age_h, "structure", "box_breakout", brk.dir, "warn", sd.BREAKOUT_1H[2],
        "1H 箱体向上破位",
        (
            f"收盘价越过确认位 {fmt_usd(brk.brk_px)}，被破位的箱体为 {box}",
            f"破位那根 K 线量能为同周期均量基线的 {volume}（温和放量）",
            f"目标位 TP1 {fmt_usd(brk.tp1)} · TP2 {fmt_usd(brk.tp2)}；关注后续收盘是否回到箱内",
        ),
        (
            ("周期", "1H"),
            ("破位方向", "向上"),
            ("箱体", box),
            ("确认位", fmt_usd(brk.brk_px)),
            ("量能倍数", volume),
            ("量能分档", "温和放量"),
            ("TP1", fmt_usd(brk.tp1)),
            ("TP2", fmt_usd(brk.tp2)),
        ),
        f"1h:{prev.start_ms}:up",
    )  # fmt: skip


def _pivot_board(ctx: PivotContext) -> tuple[tuple[str, ...], tuple[tuple[str, str], ...]]:
    """拐点确认那一刻的盘面，写成（要点两行，明细七项）；样例里这一个拐点七项都有。"""
    perp, spot, oi = ctx.perp_net_btc, ctx.spot_net_btc, ctx.oi_chg_pct
    longs, shorts, pctile = ctx.liq_long_usd_m, ctx.liq_short_usd_m, ctx.funding_pctile
    if (
        ctx.vol_x is None or perp is None or spot is None or oi is None
        or longs is None or shorts is None or pctile is None
    ):  # fmt: skip  # pragma: no cover - 样例恒有
        raise ValueError("样例的最后一个小级别拐点应带齐七项盘面")
    legs = f"永续 {fmt_qty(perp, td.SYMBOL)}、现货 {fmt_qty(spot, td.SYMBOL)}"
    note = "（负数为净卖出）" if min(perp, spot) < 0 else ""
    lines = (
        f"确认那根的成交量是此前 30 根均量的 {fmt_mult(ctx.vol_x)}；"
        f"极值以来主动净买入 {legs}{note}",
        f"极值以来持仓量 {fmt_pct(oi)}，强平多头 {fmt_m(longs)}、空头 {fmt_m(shorts)}；"
        f"资金费率在近 30 日的 {pctile:.0f}% 分位",
    )
    kv = (
        ("确认那根成交量", fmt_mult(ctx.vol_x)),
        ("永续主动净买入", fmt_qty(perp, td.SYMBOL)),
        ("现货主动净买入", fmt_qty(spot, td.SYMBOL)),
        ("持仓量变动", fmt_pct(oi)),
        ("多头被强平", fmt_m(longs)),
        ("空头被强平", fmt_m(shorts)),
        ("费率近 30 日分位", f"{pctile:.0f}%"),
    )
    return lines, kv


def _pivot() -> SentinelSeed:
    small = build_pivots_block().levels[0]
    point = small.confirmed[-1]
    if point.swing_pct is None or point.swing_atr is None or point.context is None:
        raise ValueError("样例的最后一个拐点应带上一段波动与盘面")  # pragma: no cover - 样例恒有
    board_lines, board_kv = _pivot_board(point.context)
    age_h = (point.confirmed_ms - point.extreme_ms) / data.HOUR_MS
    need = f"{fmt_mult(small.n, 1)} ATR"
    return SentinelSeed(
        (ago_ms(0) - point.confirmed_ms) / data.HOUR_MS, "structure", "pivot_confirmed", -1,
        "warn", sd.TRAP[6], "小级别高点确认",
        (
            f"4H 高点 {fmt_usd(point.price)} 已确认：自该极值的回撤达到 {need}",
            f"相对上一个已确认拐点 {fmt_pct(point.swing_pct)}，"
            f"折合 {fmt_mult(point.swing_atr)} ATR",
            f"极值所在的 4H K 线始于 {age_h:.0f} 小时前，确认于 0 小时前",
            *board_lines,
        ),
        (
            ("级别", "小级别（4H）"),
            ("类型", "高点"),
            ("拐点价", fmt_usd(point.price)),
            ("波动单位", fmt_usd(small.unit_usd or 0)),
            ("确认倍数", need),
            *board_kv,
        ),
        f"small:high:{point.extreme_ms}",
    )  # fmt: skip


def _waves() -> tuple[SentinelSeed, SentinelSeed]:
    """两次阶段切换：等到新箱体、箱体成熟。"""
    wave = build_range_block().wave
    if wave.range is None or wave.phase_duration.median_h is None:  # pragma: no cover - 样例恒有
        raise ValueError("样例波段应带箱体与历史中位时长")
    box = (
        f"依据的 4H 箱体 {fmt_span(wave.range.lo, wave.range.hi)}，"
        f"上下破位确认位 {fmt_usd(wave.range.brk_up_px)} / {fmt_usd(wave.range.brk_dn_px)}"
    )
    target, forming = wave.history[-2:]
    formed = SentinelSeed(
        data.BOX_FORMED_AGO_H, "structure", "wave_phase", 0, "info", 97_640.0,
        "波段进入「箱体形成中」", ("上一阶段为「等待新箱体」", box),
        (
            ("阶段", "1 箱体形成中"),
            ("上一阶段", "等待新箱体"),
            ("方向", "无"),
            ("本阶段历史中位时长", fmt_hours(data.FORMING_MEDIAN_H)),
        ),
        f"forming:{target.end_ms}",
    )  # fmt: skip
    matured = SentinelSeed(
        (ago_ms(0) - forming.end_ms) / data.HOUR_MS, "structure", "wave_phase", 0, "info",
        97_050.0, "波段进入「箱体成熟」",
        (
            f"上一阶段「箱体形成中」持续 {fmt_hours(forming.duration_h)}，"
            f"其间价格变动 {fmt_pct(forming.change_pct)}",
            box,
        ),
        (
            ("阶段", "2 箱体成熟"),
            ("上一阶段", "箱体形成中"),
            ("方向", "无"),
            ("本阶段历史中位时长", fmt_hours(wave.phase_duration.median_h)),
        ),
        f"mature:{forming.end_ms}",
    )  # fmt: skip
    return formed, matured


def trap_key() -> str:
    """套单的标识：进场那根 4H 在 `TRAP` 的进场时刻收盘。"""
    return f"{_TRAP_VENUE_ID}:long:{ago_ms(sd.TRAP[4] + _BAR_4H_H)}"


def _trap_kv(status: str) -> tuple[tuple[str, str], ...]:
    seed = data.TRAP
    return (
        ("场所", sd.TRAP[0]),
        ("方向", "多单"),
        ("成本区", fmt_span(sd.TRAP[2], sd.TRAP[3])),
        ("OI 增量", fmt_qty(seed.oi_delta, td.SYMBOL)),
        ("OI 增量分位阈值", fmt_size(seed.oi_p90, td.SYMBOL)),
        ("永续主动净量", fmt_qty(seed.net, td.SYMBOL)),
        ("当前状态", status),
    )


def _traps() -> tuple[SentinelSeed, SentinelSeed]:
    venue, _, zone_lo, zone_hi, entry_h, trapped_h, trapped_px = sd.TRAP
    seed, zone = data.TRAP, fmt_span(zone_lo, zone_hi)
    strength = f"中（现货 CVD ÷ 均量 {seed.strength_ratio:.2f}）"
    opened = SentinelSeed(
        entry_h, "positioning", "new_trap", 1, "info", 98_320.0, f"{venue}出现集中进场的多单",
        (
            f"进场那根 4H 的 OI 增加 {fmt_qty(seed.oi_delta, td.SYMBOL)}，为该所增量分位阈值 "
            f"{fmt_size(seed.oi_p90, td.SYMBOL)} 的 {fmt_mult(seed.oi_delta / seed.oi_p90)}",
            f"成本区 {zone}；永续主动净量 {fmt_qty(seed.net, td.SYMBOL)}，据此判为多单",
            "当前状态：成本区内；观察后续 4H 收盘相对成本区的位置",
        ),
        (("对象", f"{venue}多单"), *_trap_kv("成本区内")),
        trap_key(),
    )  # fmt: skip
    trapped = SentinelSeed(
        trapped_h, "positioning", "trap_state", -1, "warn", trapped_px, f"{venue}多单转为被套",
        (
            f"状态由「成本区内」变为「被套」；成本区 {zone}，现价 {fmt_usd(trapped_px)}",
            "4H 收盘在成本区下方，关注价格回到成本区时的解套卖压",
            f"进场后现货跟随强度：{strength}",
        ),
        (*_trap_kv("被套"), ("上一状态", "成本区内"), ("现货跟随强度", strength)),
        f"{trap_key()}:trapped",
    )  # fmt: skip
    return opened, trapped


def divergence_key() -> str:
    """背离的标识：第二个极值所在那根 1H 在 `DIVERGENCE` 的出现时刻收盘。"""
    return f"bearish:{ago_ms(sd.DIVERGENCE[2] + 1)}"


def _divergence() -> SentinelSeed:
    _, second_px, ago_h, price = sd.DIVERGENCE
    seed = data.DIVERGENCE
    first_cvd, second_cvd = (fmt_qty(v, td.SYMBOL) for v in (seed.first_cvd, seed.second_cvd))
    volume = fmt_mult(seed.vol_rel)
    return SentinelSeed(
        ago_h, "positioning", "cvd_divergence", -1, "warn", price, "1H 出现看跌背离",
        (
            f"价格创新高 {fmt_usd(second_px)}（前高 {fmt_usd(seed.first_px)}），"
            f"累计主动净量 {second_cvd} 未超过前高处的 {first_cvd}",
            f"新极值那根量能为同周期均量的 {volume}；缩量，先按假信号对待",
        ),
        (
            ("周期", "1H"),
            ("类型", "看跌背离"),
            ("判定", "待确认（缩量）"),
            ("前一极值", fmt_usd(seed.first_px)),
            ("新极值", fmt_usd(second_px)),
            ("前一极值处 CVD", first_cvd),
            ("新极值处 CVD", second_cvd),
            ("新极值量能 ÷ 同周期均量", volume),
        ),
        divergence_key(),
    )  # fmt: skip


def structure_seeds() -> tuple[SentinelSeed, ...]:
    """箱体、拐点、波段、套单、背离。"""
    return (_breakout(), _pivot(), *_waves(), *_traps(), _divergence())
