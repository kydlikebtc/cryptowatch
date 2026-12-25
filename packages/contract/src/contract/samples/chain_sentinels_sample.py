"""P3 样例：chain_sentinels 块。事件由 hl / cex / liq_est 三个样例块推出。

文案与明细照链上服务的规则逐字写，由 `services/chain/tests/sentinel/test_contract_samples.py` 对拍。
大单事件特意给到二十多条：它们把当天较早的一条重要事件挤出「最近 40 条」，只留在 `important` 里。
"""

from __future__ import annotations

from typing import Final

from contract.hl_positions import HlLiqEvent, HlPositionsBlock, SmartEvent
from contract.ladder import LadderDir
from contract.liq_est import SweptBand
from contract.samples import chain_data as cd
from contract.samples import terminal_data as td
from contract.samples.chain_ladder_sample import (
    ACTION_CN,
    PROFILE_CN,
    SIDE_CN,
    TAG_CN,
    UNCALIBRATED,
)
from contract.samples.chain_path import bar_at, typical
from contract.samples.chain_sentinel_event import chain_event
from contract.samples.chain_sentinels_cex import batch_events, price_at, taker_events
from contract.samples.hl_sample import build_hl_positions_block
from contract.samples.liq_est_sample import build_liq_est_block
from contract.samples.sentinel_texts import fmt_m, fmt_pnl, fmt_share, fmt_size, fmt_usd, fmt_utc
from contract.samples.sentinels_sample import CAT_NAMES, important_since
from contract.sentinels import (
    MAX_BLOCK_EVENTS,
    SENTINEL_CATS,
    CatCount,
    SentinelEvent,
    SentinelsBlock,
    Severity,
)

_DAY_MIN: Final = 24 * 60
_SMART_MIN_USD_M: Final = 1.0
_ADJUST_MIN_USD_M: Final = 3.0
_ALERT_LIQ_USD_M: Final = 10.0
_SWEEP_HIGH_REL: Final = 66.0
"""扫前相对强度到这个数才算强带（与 `chain_data.LIQ_PEAKS` 里标成 high 的最低一条相当）。"""
_REPORTED_TAGS: Final = ("smart", "weak")
_MEASURED: Final = "实测，只覆盖被追踪的地址"
MAGNET_AGO_MIN: Final = 95
MAGNET_ROUNDS: Final = 3
RATE_LIMIT_AGO_MIN: Final = 1_640
RATE_LIMIT_COUNT: Final = 3


# ---------------------------------------------------------------- 聪明钱与强平
def smart_rule(event: SmartEvent) -> str | None:
    """这笔动向由哪条规则报；身份、确认状态或金额不够格时为 None。"""
    if not event.confirmed or not (event.is_whale or event.tag in _REPORTED_TAGS):
        return None
    if event.action in ("add", "reduce"):
        return "hl_smart_adjust" if event.delta_usd_m >= _ADJUST_MIN_USD_M else None
    return "hl_smart_move" if event.delta_usd_m >= _SMART_MIN_USD_M else None


def _position_line(event: SmartEvent) -> str:
    if event.action == "close":
        return f"这笔之后已没有 {td.SYMBOL} 仓位"
    leverage = "" if event.leverage is None else f"，{event.leverage:g} 倍杠杆"
    entry = "—" if event.entry_px is None else fmt_usd(event.entry_px)
    liq = "接口没有给出强平价" if event.liq_px is None else f"强平价 {fmt_usd(event.liq_px)}"
    return (
        f"确认后持有{SIDE_CN[event.side]} {fmt_size(event.pos_btc, td.SYMBOL)}"
        f"（{fmt_m(event.pos_usd_m)}）{leverage}，均价 {entry}，{liq}"
    )


def _record_line(event: SmartEvent) -> str:
    note = "标签与鲸标记是实验规则"
    if event.d7 is None:
        return f"近 7 天盈亏统计暂缺；{note}"
    if event.d7.win_rate_pct is None:
        return f"近 7 天没有已平仓的回合；{note}"
    return (
        f"近 7 天 {event.d7.rounds_n} 个回合，胜率 {fmt_share(event.d7.win_rate_pct)}，"
        f"已实现 {fmt_pnl(event.d7.pnl_usd)}；{note}"
    )


def _smart(event: SmartEvent, rule_id: str) -> SentinelEvent:
    side, action = SIDE_CN[event.side], ACTION_CN[event.action]
    tag = TAG_CN[event.tag] if event.tag in _REPORTED_TAGS else ""
    who = f"{tag}{'鲸鱼' if event.is_whale else ''}"
    exits = event.action in ("close", "reduce")
    direction: LadderDir = 1 if (event.side == "long") != exits else -1
    change = fmt_size(event.delta_btc, td.SYMBOL)
    severity: Severity = "warn" if rule_id == "hl_smart_move" else "info"
    return chain_event(
        event.ts_ms, "positioning", rule_id, direction, severity, event.price,
        f"HL {who}地址{action}（{f'转为{side}' if event.action == 'flip' else side}）",
        (
            f"{event.addr_short} 变动 {change}（{fmt_m(event.delta_usd_m)}），"
            f"成交均价 {fmt_usd(event.price)}",
            _position_line(event),
            _record_line(event),
        ),
        (
            ("地址", event.addr_short),
            ("身份", f"{who} · 实验规则"),
            ("动作", action),
            ("方向", side),
            ("变动名义额", fmt_m(event.delta_usd_m)),
            ("这笔之后名义额" if event.action == "close" else "当前名义额", fmt_m(event.pos_usd_m)),
            ("杠杆", "—" if event.leverage is None else f"{event.leverage:g} 倍"),
            ("强平价", "—" if event.liq_px is None else fmt_usd(event.liq_px)),
            ("成交时刻", fmt_utc(event.ts_ms)),
            ("口径", _MEASURED),
        ),
        event.id,
    )  # fmt: skip


def _loss_line(event: HlLiqEvent) -> str:
    if event.closed_pnl_usd is None:  # pragma: no cover - 样例恒有
        return "已实现盈亏暂缺"
    return (
        f"已实现盈亏 {fmt_pnl(event.closed_pnl_usd)}，"
        f"相当于强平前账户价值的 {fmt_share(event.damage_pct)}"
    )


def _whale_liq(event: HlLiqEvent) -> SentinelEvent:
    side, amount = SIDE_CN[event.side], fmt_m(event.ntl_usd_m)
    size, pnl = fmt_size(event.size_btc, td.SYMBOL), event.closed_pnl_usd
    severity: Severity = "alert" if event.ntl_usd_m >= _ALERT_LIQ_USD_M else "warn"
    return chain_event(
        event.ts_ms, "positioning", "hl_whale_liq", -1 if event.side == "long" else 1, severity,
        event.price, f"HL 大户{side}被强平 {amount}",
        (
            f"{event.addr_short} 的 {size} {side}仓位在 {fmt_usd(event.price)} 被强平，"
            f"名义额 {amount}",
            _loss_line(event),
        ),
        (
            ("地址", event.addr_short),
            ("方向", side),
            ("数量", size),
            ("强平均价", fmt_usd(event.price)),
            ("名义额", amount),
            ("已实现盈亏", "—" if pnl is None else fmt_pnl(pnl)),
            ("伤害比例", fmt_share(event.damage_pct)),
            ("强平方式", event.method or "—"),
            ("发现时刻", fmt_utc(event.ts_ms)),
            ("口径", _MEASURED),
        ),
        event.id,
    )  # fmt: skip


# ---------------------------------------------------------------- 估算带、磁力与健康
def swept_strong(row: SweptBand) -> bool:
    """扫前是不是强带；只有强带被扫才报。"""
    return row.rel >= _SWEEP_HIGH_REL


def _sweep(row: SweptBand) -> SentinelEvent:
    side, profile = SIDE_CN[row.side], PROFILE_CN[row.profile]
    if row.actual_usd_m is None:  # pragma: no cover - 样例恒有
        raise ValueError("样例的已扫带应带实际强平额")
    actual = f"{'≥ ' if row.actual_lower_bound else ''}{fmt_m(row.actual_usd_m)}"
    return chain_event(
        row.ts_ms, "market", "liq_est_sweep", -1 if row.side == "long" else 1, "info",
        price_at(row.ts_ms), f"模型：{side}清算估算带被扫",
        (
            f"{profile} {fmt_usd(row.px)} 一带，被扫前相对强度 {row.rel:.0f}",
            f"触及前后的实际强平额，截至本轮 {actual}（同侧、各所合计）",
            "模型尚未校准，不给预计金额；估算带由 OI 增量与假设杠杆推算，不是真实持仓",
        ),
        (
            ("参数档", profile),
            ("方向", side),
            ("价位", fmt_usd(row.px)),
            ("相对强度", f"{row.rel:.0f}"),
            ("模型预计额", UNCALIBRATED),
            ("实际强平额", actual),
            ("被扫时刻", fmt_utc(row.ts_ms)),
            ("口径", "模型估算，强度只在同一张图内可比"),
        ),
        f"{row.profile}:{row.side}:{row.ts_ms}",
    )  # fmt: skip


def _magnet(hl: HlPositionsBlock) -> SentinelEvent:
    """磁力转为偏上方；数字取自 hl_positions 样例的磁力。"""
    if hl.liq_map is None or hl.liq_map.magnet is None:  # pragma: no cover - 样例恒有
        raise ValueError("样例应带清算磁力")
    magnet = hl.liq_map.magnet
    reach, bias = fmt_share(magnet.range_pct), f"{magnet.bias:+.2f}"
    up, down = fmt_m(magnet.up_w_m), fmt_m(magnet.dn_w_m)
    up_px = "—" if magnet.up_px is None else fmt_usd(magnet.up_px)
    dn_px = "—" if magnet.dn_px is None else fmt_usd(magnet.dn_px)
    return chain_event(
        cd.ago_min_ms(MAGNET_AGO_MIN), "positioning", "hl_liq_magnet", 1, "info",
        typical(bar_at(MAGNET_AGO_MIN)), "HL 清算磁力偏向上方",
        (
            f"现价上方 {reach} 以内空头待清算 {up}，下方多头待清算 {down}，偏向值 {bias}",
            f"已连续 {MAGNET_ROUNDS} 轮成立；最重的档位：上方 {up_px}，下方 {dn_px}",
        ),
        (
            ("磁力", "偏向上方"),
            ("偏向值", bias),
            ("上方空头待清算", up),
            ("下方多头待清算", down),
            ("上方最重档位", up_px),
            ("下方最重档位", dn_px),
            ("覆盖率", fmt_share(hl.coverage.pct, 1)),
            ("口径", _MEASURED),
        ),
        "up",
    )  # fmt: skip


def _rate_limited() -> SentinelEvent:
    count = RATE_LIMIT_COUNT
    return chain_event(
        cd.ago_min_ms(RATE_LIMIT_AGO_MIN), "system", "chain_data_health", 0, "info", None,
        "HL 接口触发限流",
        (
            f"近 10 分钟收到 {count} 次 429，请求已自动暂停并降速",
            "降速期间持仓刷新变慢；反复出现时检查是否有别的程序共用同一出口 IP",
        ),
        (("数据源", "hyperliquid.info"), ("近 10 分钟次数", str(count))),
        "hl_429",
    )  # fmt: skip


# ---------------------------------------------------------------- 汇总
def build_chain_sentinel_events() -> tuple[SentinelEvent, ...]:
    """全部样例事件，按 ts_ms 降序、同刻按 id 升序。"""
    hl = build_hl_positions_block()
    rules = [(event, smart_rule(event)) for event in hl.smart_events]
    rows = [
        *(_smart(event, rule_id) for event, rule_id in rules if rule_id is not None),
        *(_whale_liq(event) for event in hl.liq_events),
        *batch_events(),
        *(_sweep(row) for row in build_liq_est_block().swept if swept_strong(row)),
        *taker_events(),
        _magnet(hl),
        _rate_limited(),
    ]
    return tuple(sorted(rows, key=lambda e: (-e.ts_ms, e.id)))


def build_chain_sentinels_block() -> SentinelsBlock:
    """样例 chain_sentinels 块 payload：持仓、行情、系统三类事件，最近 40 条加重要事件。"""
    events = build_chain_sentinel_events()
    since_ms = cd.ago_min_ms(_DAY_MIN)
    important = important_since(events, since_ms)
    return SentinelsBlock(
        events=events[:MAX_BLOCK_EVENTS],
        counts_24h=tuple(
            CatCount(
                cat=cat,
                name=CAT_NAMES[cat],
                n=sum(1 for e in events if e.cat == cat and e.ts_ms >= since_ms),
            )
            for cat in SENTINEL_CATS
        ),
        rule_version=cd.CHAIN_SENTINEL_VERSION,
        important=important,
        important_n_24h=len(important),
    )
