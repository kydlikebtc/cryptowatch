"""外部族 `E_` 的因子函数（P4 规格 3.3 / 第 8 节）。

日度序列的点 `ts_ms` 是那一天的起点、`avail_ms` 是可得时刻（日末 + 发布延迟）：取数一律按可得时刻，
「上一完整 UTC 日」就是最新一个已可得的点，不必自己判断日期。
"""

from __future__ import annotations

import math
import statistics

from quant.asof import AsOf
from quant.factors._hour_grid import Probe, positive_int
from quant.factors._two_ends import (
    PCT,
    Ends,
    duration_ms,
    latest_result,
    past_missing,
    positive,
    price_ends,
    reading_at,
    worst_reason,
)
from quant.factors.declare import factor
from quant.factors.params import Params
from quant.factors.spec import RawResult
from quant.factors.windows import latest_point
from quant.series import DAY_MS, HOUR_MS

__all__ = [
    "btc_minus_qqq",
    "event_window",
    "onchain_level",
    "onchain_scaled",
    "stable_cap_change",
]


def _first_complete(probe: Probe, reader: AsOf, params: Params, span_ms: int) -> Ends | RawResult:
    """按配置顺序取第一个两端都齐的 QQQ 场所；两端绝不混用两家的价格。"""
    max_age_ms = duration_ms(params, "max_age_h", HOUR_MS)
    metrics, reasons = params.texts("qqq_metrics"), []
    for metric in metrics:
        now = positive(reading_at(reader, metric, probe.t_ms, max_age_ms))
        past = positive(reading_at(reader, metric, probe.t_ms - span_ms, max_age_ms))
        if not isinstance(now, str) and not isinstance(past, str):
            return Ends(now, past)
        if isinstance(now, str):
            reasons.append(now)
    if len(reasons) < len(metrics):  # 至少一家有最新价，缺的是一周前那端
        return past_missing(probe, probe.t_ms, metrics=metrics)
    return probe.missing(worst_reason(reasons), metrics=metrics)


@factor("stable_cap_change")
def stable_cap_change(reader: AsOf, t_ms: int, params: Params, /) -> RawResult:
    """`E_stable_chg_7d`：稳定币总市值相对 `change_d` 天前的变化，%。

    两端按 `ts_ms` 相差恰好 `change_d` 天配对；缺前一端 → `low_coverage`；最新点早于 `max_age_h` →
    `stale_input`。数据许可未清，规则里 `license_cleared=false`：照常取值，评分不用。

    params: `metric`、`change_d`、`max_age_h`。
    """
    probe = Probe("stable_cap_change", t_ms)
    metric = params.text("metric")
    latest = latest_point(reader, metric, t_ms, duration_ms(params, "max_age_h", HOUR_MS))
    if isinstance(latest, str):
        return probe.missing(latest, metric=metric)
    past_ms = latest.ts_ms - duration_ms(params, "change_d", DAY_MS)
    history = reader.points(metric, past_ms - 1, t_ms)
    past = next((p.value for p in reversed(history) if p.ts_ms == past_ms), None)
    if latest.value is None or past is None:
        return past_missing(probe, latest.avail_ms, metric=metric, missing_day_ms=past_ms)
    if past <= 0:
        return probe.missing("zero_dispersion", coverage=1.0, as_of_ms=latest.avail_ms)
    return RawResult.ok((latest.value / past - 1) * PCT, coverage=1.0, as_of_ms=latest.avail_ms)


@factor("btc_minus_qqq")
def btc_minus_qqq(reader: AsOf, t_ms: int, params: Params, /) -> RawResult:
    """`E_btc_qqq`：（BTC 永续 `window_h` 小时对数收益 − QQQ 永续同窗口对数收益）× 100，百分点。

    - BTC 两端用 `windows.price_at`；
    - QQQ 按 `qqq_metrics` 的顺序取第一个两端都齐的场所（币安优先、Bybit 备用），两端同一场所；
      每端取该时刻之前 `max_age_h` 小时内的最新点，最新一端超龄 → `stale_input`；
    - QQQ 周末与休市时段的读数来自永续盘口，不降权（自定基线，待确认）。

    params: `venue`、`market`、`qqq_metrics`、`window_h`、`max_age_h`。
    """
    probe = Probe("btc_minus_qqq", t_ms)
    span_ms = duration_ms(params, "window_h", HOUR_MS)
    btc = price_ends(probe, reader, params.text("venue"), params.text("market"), span_ms)
    if isinstance(btc, RawResult):
        return btc
    qqq = _first_complete(probe, reader, params, span_ms)
    if isinstance(qqq, RawResult):
        return qqq
    gap = math.log(btc.now.value / btc.past.value) - math.log(qqq.now.value / qqq.past.value)
    return RawResult.ok(gap * PCT, coverage=1.0, as_of_ms=t_ms)


@factor("onchain_scaled")
def onchain_scaled(reader: AsOf, t_ms: int, params: Params, /) -> RawResult:
    """`E_onchain_nrpl`：上一完整 UTC 日的值 ÷ 近 `base_days` 日 |值| 的中位数，带符号的倍数。

    基线含当日、不含更新的数据；天数少于 `min_base_days` → `short_baseline`；中位数为 0 →
    `zero_dispersion`；最新点的可得时刻早于 `t − max_age_h` → `stale_input`。

    params: `metric`、`base_days`、`min_base_days`、`max_age_h`。
    """
    probe = Probe("onchain_scaled", t_ms)
    metric = params.text("metric")
    latest = latest_point(reader, metric, t_ms, duration_ms(params, "max_age_h", HOUR_MS))
    if isinstance(latest, str) or latest.value is None:
        return probe.missing(latest if isinstance(latest, str) else "no_data", metric=metric)
    start_ms = latest.ts_ms - duration_ms(params, "base_days", DAY_MS)
    days = {
        p.ts_ms: abs(p.value)
        for p in reader.points(metric, start_ms, t_ms)
        if p.value is not None and start_ms < p.ts_ms <= latest.ts_ms
    }
    coverage = len(days) * DAY_MS / (latest.ts_ms - start_ms)
    if len(days) < positive_int(params, "min_base_days"):
        return probe.missing("short_baseline", coverage=coverage, as_of_ms=latest.avail_ms,
                             days=len(days))  # fmt: skip
    typical = statistics.median(days.values())
    if typical <= 0:
        return probe.missing("zero_dispersion", coverage=coverage, as_of_ms=latest.avail_ms)
    return RawResult.ok(latest.value / typical, coverage=coverage, as_of_ms=latest.avail_ms)


@factor("onchain_level")
def onchain_level(reader: AsOf, t_ms: int, params: Params, /) -> RawResult:
    """`E_onchain_cdd`：上一完整 UTC 日的值，单位同该序列（币·天）。

    params: `metric`、`max_age_h`。
    """
    max_age_ms = duration_ms(params, "max_age_h", HOUR_MS)
    return latest_result(Probe("onchain_level", t_ms), reader, params.text("metric"), max_age_ms)


@factor("event_window")
def event_window(reader: AsOf, t_ms: int, params: Params, /) -> RawResult:
    """`E_event_window`：t 相对高重要度宏观事件的位置：`none` / `pre_24h` / `post_4h`。

    `cal.next_high_ms` 的每个点是「写入那一刻的下一个高重要度事件时刻」。取 `(t − max_age_h, t]` 内
    全部点里出现过的事件时刻 e：存在 `0 ≤ t − e ≤ post_h` → `post_4h`；否则存在
    `0 < e − t ≤ pre_h` → `pre_24h`；否则 `none`。窗口内一个点都没有 → `stale_input` / `no_data`
    （日历断了不等于没有事件）。

    params: `metric`、`pre_h`、`post_h`、`max_age_h`。
    """
    probe = Probe("event_window", t_ms)
    metric, max_age_ms = params.text("metric"), duration_ms(params, "max_age_h", HOUR_MS)
    latest = latest_point(reader, metric, t_ms, max_age_ms)
    if isinstance(latest, str):
        return probe.missing(latest, metric=metric)
    points = reader.points(metric, t_ms - max_age_ms, t_ms)
    ahead = [p.value - t_ms for p in points if p.value is not None]
    if not ahead:
        return probe.missing("no_data", metric=metric)
    if any(0 <= -gap <= params.num("post_h") * HOUR_MS for gap in ahead):
        where = "post_4h"
    elif any(0 < gap <= params.num("pre_h") * HOUR_MS for gap in ahead):
        where = "pre_24h"
    else:
        where = "none"
    return RawResult.category(where, coverage=1.0, as_of_ms=latest.avail_ms)
