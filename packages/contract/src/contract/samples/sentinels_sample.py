"""P2 样例：sentinels 块。事件由 range / pivots 样例与背离、套单种子拼成，时间线与它们一致。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

from contract.range import Dir3
from contract.samples import structure_data as sd
from contract.samples.structure_sample import ago_ms, build_pivots_block, build_range_block
from contract.sentinels import (
    SENTINEL_CATS,
    CatCount,
    SentinelCat,
    SentinelEvent,
    SentinelsBlock,
    Severity,
    is_important,
    sentinel_event_id,
)

_DAY_H: Final = 24.0
CAT_NAMES: Final[dict[SentinelCat, str]] = {
    "structure": "结构",
    "market": "行情",
    "derivatives": "衍生品",
    "positioning": "持仓",
    "options": "期权",
    "system": "系统",
}
_CTX_BOX: Final = "4H 箱体内，位于价值区内"
_CTX_BOX_TOP: Final = "4H 箱体内，位于价值区上沿附近"
_CTX_FORMING: Final = "4H 箱体形成中"
_CTX_NONE: Final = "4H 暂无箱体，等待新箱体"


@dataclass(frozen=True, slots=True)
class _Seed:
    ago_h: float
    cat: SentinelCat
    rule_id: str
    dir: Dir3
    severity: Severity
    price: float | None
    title: str
    lines: tuple[str, ...]
    context: str | None
    kv: tuple[tuple[str, str], ...]
    dedup_key: str


def usd(value: float) -> str:
    """价格的统一写法：千分位、不带小数（有小数时保留 1 位）。"""
    return f"{value:,.0f}" if float(value).is_integer() else f"{value:,.1f}"


def _breakout_seed() -> _Seed:
    block = build_range_block()
    brk, prev = block.range_1h.breakout, block.range_1h.prev_range
    if brk is None or prev is None:  # pragma: no cover - 样例恒有
        raise ValueError("样例 1H 箱体应带破位信息")
    close = sd.BREAKOUT_1H[2]
    return _Seed(
        ago_h=brk.age_h,
        cat="structure",
        rule_id="box_breakout",
        dir=brk.dir,
        severity="warn",
        price=close,
        title="1H 箱体向上破位",
        lines=(
            f"收盘 {usd(close)} 越过确认位 {usd(brk.brk_px)}",
            f"量能为 30 日均量的 {brk.vol_rel} 倍（温和放量）",
            f"目标位 TP1 {usd(brk.tp1)} · TP2 {usd(brk.tp2)}",
        ),
        context=_CTX_BOX,
        kv=(
            ("周期", "1H"),
            ("箱体", f"{usd(prev.low)} – {usd(prev.high)}"),
            ("确认位", usd(brk.brk_px)),
            ("量能倍数", f"{brk.vol_rel}"),
            ("TP1", usd(brk.tp1)),
            ("TP2", usd(brk.tp2)),
        ),
        dedup_key=f"box_breakout:1h:{prev.start_ms}:up",
    )


def _pivot_seed() -> _Seed:
    small = build_pivots_block().levels[0]
    pivot = small.confirmed[-1]
    return _Seed(
        ago_h=(ago_ms(0) - pivot.confirmed_ms) / 3_600_000,
        cat="structure",
        rule_id="pivot_confirmed",
        dir=-1,
        severity="warn",
        price=sd.TRAP[6],
        title="小级别高点确认",
        lines=(
            f"4H 高点 {usd(pivot.price)} 确认：自高点回撤已达 {small.n} 倍 ATR",
            f"上一段涨幅 {pivot.swing_pct}%",
        ),
        context=_CTX_BOX,
        kv=(
            ("级别", "小（4H）"),
            ("拐点价", usd(pivot.price)),
            ("波动单位", usd(small.unit_usd or 0)),
        ),
        dedup_key=f"pivot_confirmed:small:high:{pivot.extreme_ms}",
    )


def _trap_seeds() -> tuple[_Seed, _Seed]:
    venue, _, zone_lo, zone_hi, entry_h, trapped_h, trapped_px = sd.TRAP
    zone = f"{usd(zone_lo)} – {usd(zone_hi)}"
    key = f"binance:long:{ago_ms(entry_h + 4)}"
    opened = _Seed(
        ago_h=entry_h,
        cat="positioning",
        rule_id="new_trap",
        dir=1,
        severity="info",
        price=98_320.0,
        title=f"{venue}出现集中开多",
        lines=("该根 4H 持仓增量进入近 30 日前 10%，主动净买为正", f"成本区 {zone}"),
        context=_CTX_BOX_TOP,
        kv=(
            ("场所", venue),
            ("方向", "多单"),
            ("成本区", zone),
            ("强度", "待定（进场后 3 根内评估）"),
        ),
        dedup_key=f"new_trap:{key}",
    )
    trapped = _Seed(
        ago_h=trapped_h,
        cat="positioning",
        rule_id="trap_state",
        dir=-1,
        severity="warn",
        price=trapped_px,
        title=f"{venue}多单被套",
        lines=(f"4H 收盘 {usd(trapped_px)} 跌出成本区 {zone}", "跌破那根量能高于均量，按有效处理"),
        context=_CTX_BOX,
        kv=(("场所", venue), ("方向", "多单"), ("成本区", zone), ("状态", "被套"), ("强度", "中")),
        dedup_key=f"trap_state:{key}:trapped",
    )
    return opened, trapped


def _divergence_seed() -> _Seed:
    direction, level, ago_h, price = sd.DIVERGENCE
    return _Seed(
        ago_h=ago_h,
        cat="positioning",
        rule_id="cvd_divergence",
        dir=-1 if direction < 0 else 1,
        severity="warn",
        price=price,
        title="1H 看跌背离（CVD）",
        lines=(
            f"价格创 24 根内新高 {usd(level)}，永续 CVD 未同步创新高",
            "第二个高点量能不足均量，先按假信号对待，等待放量确认",
        ),
        context=_CTX_BOX_TOP,
        kv=(("周期", "1H"), ("价位", usd(level)), ("判定", "待确认（缩量）")),
        dedup_key=f"cvd_divergence:bearish:{ago_ms(ago_h + 1)}",
    )


def _other_seeds() -> tuple[_Seed, ...]:
    return (
        _Seed(6.0, "options", "maxpain_shift", 0, "info", 97_180.0, "12-25 交割日持仓变动",
              ("未平仓量较 24 小时前增加 16.2%", "痛点 95,000，较 24 小时前持平"),
              _CTX_BOX, (("交割日", "2026-12-25"), ("痛点", "95,000"), ("OI 变动", "+16.2%")),
              "maxpain_shift:2026-12-25:oi"),
        _Seed(10.0, "structure", "wave_phase", 0, "info", 97_050.0, "波段进入「箱体成熟」",
              ("4H 箱龄 44 小时，达到历史中位数", "留意上沿 98,600 与下沿 95,800 的破位确认"),
              _CTX_BOX, (("阶段", "2 箱体成熟"), ("上一阶段", "1 箱体形成中")),
              f"wave_phase:mature:{ago_ms(10.0)}"),
        _Seed(14.0, "market", "liq_burst", -1, "alert", sd.TRAP[6], "多头强平放量",
              ("近 5 分钟强平额 $18.4M，为 7 日同窗口均值的 4.6 倍", "多头 $16.9M · 空头 $1.5M"),
              _CTX_BOX, (("强平额", "$18.4M"), ("倍数", "4.6"), ("口径", "币安 + Bybit，下限估计")),
              f"liq_burst:long:{ago_ms(14.0)}"),
        _Seed(14.25, "market", "price_spike", -1, "warn", 96_710.0, "15 分钟急跌 0.92%",
              ("跌幅相当于 2.2 倍 1H ATR", "量能为 7 日同窗口均量的 3.1 倍、30 日的 3.4 倍"),
              _CTX_BOX_TOP, (("涨跌幅", "-0.92%"), ("ATR 倍数", "2.2"), ("量能/7日", "3.1")),
              f"price_spike:down:{ago_ms(14.25)}"),
        _Seed(30.0, "structure", "wave_phase", 0, "info", 97_640.0, "波段进入「箱体形成中」",
              ("4H 新箱体成立：95,800 – 98,600", "箱宽 2,800，约 2.98 倍 ATR"),
              _CTX_FORMING, (("阶段", "1 箱体形成中"), ("箱体", "95,800 – 98,600")),
              f"wave_phase:forming:{ago_ms(30.0)}"),
        _Seed(41.5, "system", "data_health", 0, "info", None, "数据源异常：deribit.rest",
              ("已连续 5 分钟以上取不到数据，期权相关读数暂停更新",),
              _CTX_NONE, (("数据源", "deribit.rest"), ("持续", "6 分钟")),
              "data_health:deribit.rest"),
    )  # fmt: skip


def _event(seed: _Seed) -> SentinelEvent:
    ts_ms = ago_ms(seed.ago_h)
    return SentinelEvent(
        id=sentinel_event_id(seed.dedup_key, ts_ms),
        ts_ms=ts_ms,
        cat=seed.cat,
        rule_id=seed.rule_id,
        rule_version=sd.SENTINEL_RULE_VERSION,
        dir=seed.dir,
        severity=seed.severity,
        price=seed.price,
        title=seed.title,
        lines=seed.lines,
        context=seed.context,
        kv=seed.kv,
        dedup_key=seed.dedup_key,
    )


def build_sentinel_events() -> tuple[SentinelEvent, ...]:
    """全部样例事件，按 ts_ms 降序、同刻按 id 升序。"""
    seeds = (_breakout_seed(), _pivot_seed(), *_trap_seeds(), _divergence_seed(), *_other_seeds())
    return tuple(sorted((_event(seed) for seed in seeds), key=lambda e: (-e.ts_ms, e.id)))


def important_since(events: tuple[SentinelEvent, ...], since_ms: int) -> tuple[SentinelEvent, ...]:
    """`since_ms` 以来的重要事件，保持原有顺序（样例远少于上限，不涉及取舍）。"""
    return tuple(e for e in events if e.ts_ms >= since_ms and is_important(e))


def build_sentinels_block() -> SentinelsBlock:
    """样例 sentinels 块 payload：11 条事件，覆盖 5 个类别、三档严重度。"""
    events = build_sentinel_events()
    since_ms = ago_ms(_DAY_H)
    important = important_since(events, since_ms)
    return SentinelsBlock(
        events=events,
        counts_24h=tuple(
            CatCount(
                cat=cat,
                name=CAT_NAMES[cat],
                n=sum(1 for e in events if e.cat == cat and e.ts_ms >= since_ms),
            )
            for cat in SENTINEL_CATS
        ),
        rule_version=sd.SENTINEL_RULE_VERSION,
        important=important,
        important_n_24h=len(important),
    )
