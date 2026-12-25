"""sentinels 样例里的行情、期权、宏观与系统类事件。"""

from __future__ import annotations

import math
from typing import Final

from contract.range import Dir3
from contract.samples import sentinels_data as data
from contract.samples import structure_data as sd
from contract.samples import terminal_data as td
from contract.samples.chain_path import MINUTE_MS, bar_at, typical
from contract.samples.sentinel_texts import (
    fmt_mult,
    fmt_pct,
    fmt_size,
    fmt_usd,
    fmt_usd_m,
    fmt_utc,
)
from contract.samples.sentinels_data import SentinelSeed
from contract.samples.structure_sample import ago_ms

_MACRO_VERSION: Final = sd.MACRO_SENTINEL_RULE_VERSION
_WORDS: Final[dict[Dir3, str]] = {1: "上涨", -1: "下跌", 0: "持平"}


def _maxpain() -> SentinelSeed:
    oi, pain = next(row[1:3] for row in td.EXPIRIES if row[0] == data.MAXPAIN_EXPIRY)
    then_oi = data.MAXPAIN_OI_24H_AGO
    now, then, px = fmt_size(oi, td.SYMBOL), fmt_size(then_oi, td.SYMBOL), fmt_usd(pain)
    change = fmt_pct((oi - then_oi) * 100 / then_oi)
    return SentinelSeed(
        6.0, "options", "maxpain_shift", 0, "info", 97_180.0,
        f"{data.MAXPAIN_EXPIRY} 交割日持仓增加",
        (
            f"持仓量 {then} → {now}（{change}），对比 24 小时前",
            f"该交割日痛点 {px}；关注持仓变动是否集中在个别行权价",
        ),
        (
            ("交割日", data.MAXPAIN_EXPIRY),
            ("对比时点", "24 小时前"),
            ("痛点", px),
            ("此前痛点", px),
            ("痛点变动", fmt_pct(0.0)),
            ("持仓量", now),
            ("此前持仓量", then),
            ("持仓量变动", change),
            ("触发线", "痛点 ≥ 3.0% 或 持仓量 ≥ 15.0%"),
        ),
        f"{data.MAXPAIN_EXPIRY}:oi",
    )  # fmt: skip


def _liq_burst() -> SentinelSeed:
    seed, ago_h = data.LIQ_BURST, sd.TRAP[5]
    total = seed.long_usd + seed.short_usd
    amount, longs, shorts = (fmt_usd_m(v) for v in (total, seed.long_usd, seed.short_usd))
    times_7d, times_30d = (fmt_mult(total / b, 1) for b in (seed.base_7d_usd, seed.base_30d_usd))
    return SentinelSeed(
        ago_h, "market", "liq_burst", -1, "alert", sd.TRAP[6], "多头强平放量",
        (
            f"近 5 分钟强平额 {amount}，为近 7 日同长度窗口均值的 {times_7d}、"
            f"近 30 日的 {times_30d}",
            f"多头 {longs} · 空头 {shorts}，以多头被动平仓为主",
        ),
        (
            ("窗口", "5 分钟"),
            ("强平额", amount),
            ("多头被强平", longs),
            ("空头被强平", shorts),
            ("性质", "以多头被动平仓为主"),
            ("近 7 日均值", fmt_usd_m(seed.base_7d_usd, 2)),
            ("倍数", times_7d),
            ("近 30 日倍数", times_30d),
            ("触发线", "3.0 倍且不低于 $1.0M"),
            ("场所", "币安 + Bybit"),
            ("口径", "下限估计（强平流为抽样 / 限频推送）"),
        ),
        f"long:{ago_ms(ago_h) - 5 * MINUTE_MS}",
    )  # fmt: skip


def _price_spike() -> SentinelSeed:
    seed, ago_h = data.PRICE_SPIKE, 14.25
    change = fmt_pct((seed.end_px / seed.start_px - 1) * 100)
    span = f"{fmt_usd(seed.start_px)} → {fmt_usd(seed.end_px)}"
    times = fmt_mult(abs(seed.end_px - seed.start_px) / data.ATR_1H)
    vol_7d, vol_30d = fmt_mult(seed.vol_7d), fmt_mult(seed.vol_30d)
    return SentinelSeed(
        ago_h, "market", "price_spike", -1, "warn", seed.end_px, "15 分钟急跌",
        (
            f"15 分钟涨跌 {change}（{span}），相当于 1H ATR 的 {times}",
            f"成交量为近 7 日同时段均量的 {vol_7d}、近 30 日的 {vol_30d}",
            "放量（对比近 30 日同时段均量）",
        ),
        (
            ("窗口", "15 分钟"),
            ("涨跌幅", change),
            ("起止价", span),
            ("1H ATR", fmt_usd(data.ATR_1H)),
            ("ATR 倍数", times),
            ("触发线", "1.5 倍 ATR"),
            ("量能 / 7 日同时段", vol_7d),
            ("量能 / 30 日同时段", vol_30d),
        ),
        f"down:{ago_ms(ago_h) - 15 * MINUTE_MS}",
    )  # fmt: skip


def _data_health() -> SentinelSeed:
    source, minutes = data.OUTAGE
    ago_min = 2_490
    return SentinelSeed(
        ago_min / 60, "system", "data_health", 0, "info", typical(bar_at(ago_min)),
        f"数据源 {source} 异常",
        (
            f"{source} 已 {minutes} 分钟没有成功响应（触发线 5 分钟）",
            "依赖它的读数可能滞后或缺失，恢复前留意相关面板的时效",
        ),
        (("数据源", source), ("已中断", f"{minutes} 分钟"), ("触发线", "5 分钟")),
        source,
    )  # fmt: skip


def _macro_upcoming() -> SentinelSeed:
    release, ago_min = data.RELEASE, data.RELEASE_AGO_MIN + 30
    when = fmt_utc(release.ts_ms)
    return SentinelSeed(
        ago_min / 60, "market", "macro_upcoming", 0, "warn", typical(bar_at(ago_min)),
        "CPI 约 30 分钟后公布",
        (
            f"{release.title}，预定 {when} 公布",
            f"日程已与官方核对（{fmt_utc(release.verified_ms or 0)}）",
            "只有日程，没有预期值与实际值；留意公布前后的波动",
        ),
        (
            ("公布时刻", when),
            ("剩余", "约 30 分钟"),
            ("日程", "已校验"),
            ("来源", release.source),
        ),
        f"{release.ts_ms}:{release.kind}",
        _MACRO_VERSION,
    )  # fmt: skip


def _macro_reaction() -> SentinelSeed:
    release, bars = data.RELEASE, data.release_bars()
    ago_min = data.RELEASE_AGO_MIN - data.SETTLE_MIN
    start_px, end_px = bars[0].open, bars[-1].close
    pct = round((end_px / start_px - 1) * 100, 2) + 0.0
    direction: Dir3 = 0 if pct == 0 else 1 if pct > 0 else -1
    span = f"{fmt_usd(start_px)} → {fmt_usd(end_px)}"
    times, volume = fmt_mult(abs(end_px - start_px) / data.ATR_1H), fmt_mult(data.RELEASE_VOL_30D)
    when = fmt_utc(release.ts_ms)
    return SentinelSeed(
        ago_min / 60, "market", "macro_reaction", direction, "info", typical(bar_at(ago_min)),
        f"CPI 公布后 15 分钟{_WORDS[direction]}",
        (
            f"15 分钟涨跌 {fmt_pct(pct)}（{span}），相当于 1H ATR 的 {times}",
            f"成交量为近 30 日同时段均量的 {volume}",
            f"按官方日程 {when} 起算，不含公布的实际数值",
        ),
        (
            ("公布时刻", when),
            ("日程", "已校验"),
            ("窗口", "15 分钟"),
            ("涨跌幅", fmt_pct(pct)),
            ("起止价", span),
            ("1H ATR", fmt_usd(data.ATR_1H)),
            ("ATR 倍数", times),
            ("量能 / 30 日同时段", volume),
        ),
        f"{release.ts_ms}",
        _MACRO_VERSION,
    )  # fmt: skip


def _onchain_loss() -> SentinelSeed:
    seed, ago_min = data.ONCHAIN_LOSS, 1_560
    ts_ms = ago_ms(ago_min / 60)
    ended_h = math.floor((ts_ms - seed.day_ms - data.DAY_MS) / data.HOUR_MS)
    day = f"{fmt_utc(seed.day_ms).split(maxsplit=1)[0]}（UTC）"
    amount, times = fmt_usd_m(seed.value_usd), fmt_mult(seed.value_usd / seed.mean_usd)
    pctile = f"{seed.below_n / seed.base_n * 100:.0f}%"
    return SentinelSeed(
        ago_min / 60, "market", "onchain_loss", 0, "info", typical(bar_at(ago_min)),
        "链上已实现亏损处于近 90 天高位",
        (
            f"{day}全天已实现亏损 {amount}，为此前 90 天日均的 {times}，分位 {pctile}",
            "按每枚币上次移动时的价格估算，含转账与换手，不等于交易所的成交",
            f"日度数据，有发布延迟：这一天已结束 {ended_h} 小时，不是此刻正在发生的事",
            "链上数据：Bitview (bitview.space)，CC BY 4.0",
        ),
        (
            ("数据日期", day),
            ("已实现亏损", amount),
            ("90 天日均的倍数", times),
            ("90 天分位", pctile),
            ("来源", "Bitview"),
        ),
        f"{seed.day_ms}",
        _MACRO_VERSION,
    )  # fmt: skip


def flow_seeds() -> tuple[SentinelSeed, ...]:
    """痛点、强平、急动、数据源、宏观。

    没有 `stablecoin_shift`：宏观样例里稳定币总市值近 7 日只变了 0.42%，到不了 1.5% 的门槛。
    """
    return (
        _maxpain(), _liq_burst(), _price_spike(), _data_health(),
        _macro_upcoming(), _macro_reaction(), _onchain_loss(),
    )  # fmt: skip
