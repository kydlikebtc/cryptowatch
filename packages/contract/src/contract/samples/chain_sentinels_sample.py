"""P3 样例：chain_sentinels 块。事件由 hl / cex / liq_est 三个样例块推出，`context` 恒为 null。"""

from __future__ import annotations

from typing import Final

from contract.cex_positions import BatchItem
from contract.hl_positions import HlLiqEvent, SmartEvent
from contract.ladder import LadderDir
from contract.liq_est import SweptBand
from contract.samples import chain_data as cd
from contract.samples.cex_sample import build_cex_positions_block
from contract.samples.chain_ladder_sample import (
    ACTION_CN,
    PROFILE_CN,
    SIDE_CN,
    TAG_CN,
    UNCALIBRATED,
    VENUE_CN,
    usd_amount,
)
from contract.samples.chain_path import bar_at, typical
from contract.samples.hl_sample import build_hl_positions_block
from contract.samples.liq_est_sample import build_liq_est_block
from contract.samples.sentinels_sample import CAT_NAMES, usd
from contract.sentinels import (
    SENTINEL_CATS,
    CatCount,
    SentinelCat,
    SentinelEvent,
    SentinelsBlock,
    Severity,
    sentinel_event_id,
)

Kv = tuple[tuple[str, str], ...]
_DAY_MIN: Final = 24 * 60
_SMART_MIN_USD_M: Final = 1.0
_ALERT_LIQ_USD_M: Final = 10.0
_CLEARED_CN: Final = {"stop": "止损", "profit": "止盈", "flat": "平出"}


def _event(
    ts_ms: int,
    cat: SentinelCat,
    rule_id: str,
    direction: LadderDir,
    severity: Severity,
    price: float | None,
    title: str,
    lines: tuple[str, ...],
    kv: Kv,
    key: str,
) -> SentinelEvent:
    dedup_key = f"{rule_id}:{key}"
    return SentinelEvent(
        id=sentinel_event_id(dedup_key, ts_ms),
        ts_ms=ts_ms,
        cat=cat,
        rule_id=rule_id,
        rule_version=cd.CHAIN_SENTINEL_VERSION,
        dir=direction,
        severity=severity,
        price=price,
        title=title,
        lines=lines,
        context=None,
        kv=kv,
        dedup_key=dedup_key,
    )


def _smart_move(event: SmartEvent) -> SentinelEvent:
    tag = "画像中" if event.tag is None else TAG_CN[event.tag]
    word = SIDE_CN[event.side]
    up = (event.side == "long") != (event.action == "close")
    return _event(
        event.ts_ms, "positioning", "hl_smart_move", 1 if up else -1, "warn", event.price,
        f"HL {tag}{'鲸' if event.is_whale else ''}地址{ACTION_CN[event.action]}（{word}）",
        (
            f"{event.addr_short} 变动 {event.delta_btc:g} BTC（{usd_amount(event.delta_usd_m)}）",
            f"当前持仓 {event.pos_btc:g} BTC，已按实际仓位确认",
        ),
        (("标签", f"{tag} · 实验规则"), ("动作", ACTION_CN[event.action]), ("口径", "实测")),
        event.id,
    )  # fmt: skip


def _whale_liq(event: HlLiqEvent) -> SentinelEvent:
    word = SIDE_CN[event.side]
    severity: Severity = "alert" if event.ntl_usd_m >= _ALERT_LIQ_USD_M else "warn"
    return _event(
        event.ts_ms, "positioning", "hl_whale_liq", -1 if event.side == "long" else 1, severity,
        event.price, f"HL 大户{word}被强平",
        (
            f"{event.addr_short} 的 {event.size_btc:g} BTC {word}仓位在 {usd(event.price)} 被强平",
            f"名义额 {usd_amount(event.ntl_usd_m)}，伤害比例 {event.damage_pct:.0f}%",
        ),
        (("方向", word), ("名义额", usd_amount(event.ntl_usd_m)), ("口径", "实测")),
        event.id,
    )  # fmt: skip


def _batch_kv(venue: str, item: BatchItem) -> Kv:
    return (
        ("场所", venue),
        ("方向", SIDE_CN[item.side]),
        ("成本区", f"{usd(item.cost_lo)} – {usd(item.cost_hi)}"),
        ("口径", "估算"),
    )


def _batch_events() -> list[SentinelEvent]:
    rows: list[SentinelEvent] = []
    for group in build_cex_positions_block().batches:
        venue = VENUE_CN[group.venue]
        for item in group.items:
            if item.side == "unknown":
                continue
            direction: LadderDir = 1 if item.side == "long" else -1
            kv = _batch_kv(venue, item)
            rows.append(_event(
                item.first_ms + 3_600_000, "positioning", "cex_batch_new", direction, "info",
                item.cost_mid, f"{venue}出现新的{SIDE_CN[item.side]}批次（估算）",
                (f"规模不少于 {item.size_btc:,.0f} BTC（{usd_amount(item.size_usd_m)}）",
                 f"估算成本中值 {usd(item.cost_mid)}"),
                kv, item.id,
            ))  # fmt: skip
            if item.status in ("stopping_out", "cleared"):
                reason = item.cleared_reason
                tail = "" if reason is None else f"，以{_CLEARED_CN[reason]}为主"
                retained = "—" if item.retained_pct is None else f"{item.retained_pct:.0f}%"
                rows.append(_event(
                    item.status_since_ms, "positioning", "cex_batch_state",
                    -1 if item.side == "long" else 1, "warn", item.cost_mid,
                    f"{venue}{SIDE_CN[item.side]}批次：{item.status_label}（估算）",
                    (f"留存 {retained}{tail}",),
                    (*kv, ("状态", item.status_label)), f"{item.id}:{item.status}",
                ))  # fmt: skip
    return rows


def _sweep(row: SweptBand) -> SentinelEvent:
    actual = "—" if row.actual_usd_m is None else f"≥ {usd_amount(row.actual_usd_m)}"
    return _event(
        row.ts_ms, "market", "liq_est_sweep", -1 if row.side == "long" else 1, "info", row.px,
        f"模型：{SIDE_CN[row.side]}清算估算带被扫",
        (f"{PROFILE_CN[row.profile]}价位 {usd(row.px)}，扫前相对强度 {row.rel:.0f}",
         f"前后 5 分钟实际强平额 {actual}"),
        (("模型预计额", UNCALIBRATED), ("实际强平额", actual), ("口径", "模型估算")),
        f"{row.profile}:{row.side}:{row.px:g}:{row.ts_ms}",
    )  # fmt: skip


def _other_events() -> list[SentinelEvent]:
    magnet_px, big_px = typical(bar_at(95)), typical(bar_at(299))
    return [
        _event(cd.ago_min_ms(95), "positioning", "hl_liq_magnet", 1, "info", magnet_px,
               "HL 清算磁力转为偏上方",
               ("上方空头待清算额明显多于下方多头", "已连续 3 轮成立"),
               (("上一状态", "平衡"), ("口径", "实测")), f"up:{cd.ago_min_ms(95)}"),
        _event(cd.event_ms(299), "market", "big_taker_trade", 1, "info", big_px,
               "币安出现大额主动买入",
               ("单笔母单名义额不低于 $1.0M", "拆单与冰山单识别不出来，做市对冲单会被计入"),
               (("场所", "币安"), ("方向", "主动买")), f"binance:buy:{cd.event_ms(299)}"),
        _event(cd.ago_min_ms(1_640), "system", "chain_data_health", 0, "info", None,
               "HL 接口触发限流",
               ("已全体暂停 5 秒，随后半速运行 60 秒",),
               (("数据源", "hyperliquid.info"),), f"hl_429:{cd.ago_min_ms(1_640)}"),
    ]  # fmt: skip


def build_chain_sentinel_events() -> tuple[SentinelEvent, ...]:
    """全部样例事件，按 ts_ms 降序、同刻按 id 升序。"""
    hl = build_hl_positions_block()
    rows = [
        _smart_move(e)
        for e in hl.smart_events
        if e.confirmed
        and e.action in ("open", "flip", "close")
        and e.delta_usd_m >= _SMART_MIN_USD_M
    ]
    rows += [_whale_liq(e) for e in hl.liq_events]
    rows += _batch_events()
    rows += [_sweep(row) for row in build_liq_est_block().swept]
    rows += _other_events()
    return tuple(sorted(rows, key=lambda e: (-e.ts_ms, e.id)))


def build_chain_sentinels_block() -> SentinelsBlock:
    """样例 chain_sentinels 块 payload：持仓、行情、系统三类事件。"""
    events = build_chain_sentinel_events()
    since_ms = cd.ago_min_ms(_DAY_MIN)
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
        rule_version=cd.CHAIN_SENTINEL_VERSION,
    )
