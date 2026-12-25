"""成交回补的纯计算部分：先补哪一段、补回来的数据可不可信。不碰网络与存储。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final

from market.domain import Bar1m
from market.domain_p6 import TradeFillBatch
from market.runtime.tuning import DAY_MS, HOUR_MS, MINUTE_MS, floor_minute

__all__ = [
    "FillCheck",
    "FillPolicy",
    "MinuteFlow",
    "Window",
    "blocked_windows",
    "check_flows",
    "plan_window",
    "spans",
]

_RETENTION_MARGIN_MS: Final = HOUR_MS
_PCT: Final = 100.0
_DEV_DIGITS: Final = 6


@dataclass(frozen=True, slots=True)
class Window:
    """一段整分钟，左闭右开。"""

    start_ms: int
    end_ms: int

    def __contains__(self, open_ms: int) -> bool:
        return self.start_ms <= open_ms < self.end_ms


@dataclass(frozen=True, slots=True)
class MinuteFlow:
    """补回来的一分钟：主动买、主动卖（标的币）与笔数。"""

    buy_base: float = 0.0
    sell_base: float = 0.0
    trades: int = 0


@dataclass(frozen=True, slots=True)
class FillPolicy:
    """成交回补的参数。

    Attributes:
        days: 往回补多少天。
        retention_ms: 行情库的保留期；补得比它还早会被清掉、再被当成缺口反复补，所以起点还要
            离清理线留一小时余量。None 表示不清理。
        batch_min: 一批最多多少分钟：一批做完才落库，被打断时最多白做一批。
        settle_min: 最近这么多分钟不碰：实时成交流的修订期还没过，K 线也可能没写全。
        margin_min: 两侧各多取几分钟，好与实时的完整桶比对；与 1m K 线逐分钟比时也算在内。
        max_dev_pct: 偏差超过这个百分比算对不上：与实时完整桶比合计，与 1m K 线逐分钟比。
        max_odd_pct: 与自己那根 K 线对不上的分钟超过这个百分比，整批不写。交易所个别 K 线本来就
            不准（偏大偏小都有，重取也不变），一两根对不上说明不了什么；过半对不上才像是取错了。
        retry_h: 比对不过的一批隔多久再试。
        skip_h: 成交编号对不上（接口缺号等）的一段隔多久再试；只记在内存里。
        page: 每页条数（接口上限）；parallel: 同时翻几页。
        idle_s: 没有缺口时隔多久再看一次。
        cooldown_s / cooldown_max_s: 请求失败后歇多久，连续失败逐次翻倍、直到上限。
        alarm_failures: 连续失败多少次才进健康。
    """

    days: int
    retention_ms: int | None = None
    batch_min: int = 30
    settle_min: int = 5
    margin_min: int = 2
    max_dev_pct: float = 1.0
    max_odd_pct: float = 50.0
    retry_h: float = 6.0
    skip_h: float = 1.0
    page: int = 1000
    parallel: int = 2
    idle_s: float = 60.0
    cooldown_s: float = 60.0
    cooldown_max_s: float = 3600.0
    alarm_failures: int = 3

    def __post_init__(self) -> None:
        positives = (
            self.days, self.batch_min, self.settle_min, self.max_dev_pct,
            self.retry_h, self.skip_h, self.page, self.parallel, self.idle_s, self.cooldown_s,
            self.alarm_failures,
        )  # fmt: skip
        if min(positives) <= 0 or self.margin_min < 0 or self.cooldown_max_s < self.cooldown_s:
            raise ValueError("FillPolicy 的参数必须为正，且 cooldown_max_s ≥ cooldown_s")
        if not 0 < self.max_odd_pct < _PCT:
            raise ValueError("FillPolicy 的 max_odd_pct 必须在 0 与 100 之间，两头都不含")

    def start_ms(self, now_ms: int) -> int:
        """最早补到哪一分钟。"""
        oldest = floor_minute(now_ms) - self.days * DAY_MS
        if self.retention_ms is None:
            return oldest
        return max(oldest, floor_minute(now_ms - self.retention_ms) + _RETENTION_MARGIN_MS)

    def end_ms(self, now_ms: int) -> int:
        """最晚补到哪一分钟（不含）。"""
        return floor_minute(now_ms) - self.settle_min * MINUTE_MS


def blocked_windows(
    batches: Sequence[TradeFillBatch], now_ms: int, policy: FillPolicy
) -> tuple[Window, ...]:
    """还没到重试时刻的批次所占的时段。

    重试时刻比最长的歇息期还远，说明记录之后系统时钟往回跳过：不认，否则这一段会一直补不了。
    """
    latest = now_ms + round(policy.retry_h * HOUR_MS)
    return tuple(
        Window(batch.start_ms, batch.end_ms)
        for batch in batches
        if now_ms < batch.retry_ms <= latest
    )


def spans(minutes: frozenset[int]) -> tuple[Window, ...]:
    """把一些整分钟按首尾相接并成几段，从早到晚。"""
    starts = sorted(ms for ms in minutes if ms - MINUTE_MS not in minutes)
    ends = sorted(ms + MINUTE_MS for ms in minutes if ms + MINUTE_MS not in minutes)
    return tuple(Window(start, end) for start, end in zip(starts, ends, strict=True))


def plan_window(
    gaps: Sequence[int], blocked: Sequence[Window], policy: FillPolicy
) -> Window | None:
    """下一批补哪一段：最近的缺口优先，往更早并到一批的上限；没有可补的为 None。

    只并首尾相接的：一批里每一分钟都是补回来的，每小时的残缺桶核对才认得出「这些已经是全的」
    （见 `market.storage.p6` 的 `_REFILLED`）。夹着一分钟没缺的，其中 K 线偏大的分钟就会反复改标、
    反复重补。

    Args:
        gaps: 缺主动买卖量的分钟，升序。
        blocked: 暂时不碰的时段；一批不会跨过它们。
    """
    barred = {ms for window in blocked for ms in range(window.start_ms, window.end_ms, MINUTE_MS)}
    newest: int | None = None
    oldest = 0
    for open_ms in reversed(gaps):
        if open_ms in barred:
            if newest is None:
                continue
            break
        if newest is None:
            newest = oldest = open_ms
            continue
        apart = oldest - open_ms > MINUTE_MS
        too_long = newest + MINUTE_MS - open_ms > policy.batch_min * MINUTE_MS
        if apart or too_long:
            break
        oldest = open_ms
    return None if newest is None else Window(oldest, newest + MINUTE_MS)


@dataclass(frozen=True, slots=True)
class FillCheck:
    """一批补回数据的比对结论。

    Attributes:
        targets: 该写入的分钟：有 K 线、还没有可用的买卖量。
        overlap_minutes: 与实时完整桶比了几分钟；overlap_dev_pct: 买、卖两侧偏差之和占合计的
            百分比（买卖方向弄反也查得出来），没有可比的为 None。
        volume_dev_pct: 要写入的分钟，成交量合计与交易所 1m K 线合计的偏差，百分数。只作记录。
        compared_minutes: 与 1m K 线逐分钟比了几分钟，含两侧余量；两边都没有成交的不算。
        odd_minutes: 其中对不上的那些。
        untrusted: 标着完整、却与自己那根 K 线对不上的实时桶，不当尺子用。
        live_ok: 没有与实时完整桶对不上（附近没有可比的也算）。为假说明取数或解析可能有错；为真而
            `ok` 为假，就只是与 1m K 线对不上的分钟太多。
        proves_source: 与实时桶对得上，而且那几分钟买卖之差占合计超过 `max_dev_pct`：买卖方向弄反时
            偏差是这个差的两倍，必然过不了，所以能证明取数与解析是好的。
        ok: 两把尺子都过了，可以写入。
    """

    targets: tuple[int, ...]
    overlap_minutes: int
    overlap_dev_pct: float | None
    volume_dev_pct: float
    compared_minutes: int
    odd_minutes: tuple[int, ...]
    untrusted: tuple[int, ...]
    live_ok: bool
    proves_source: bool
    ok: bool


def _dev_pct(diff: float, base: float) -> float:
    if base <= 0:
        return 0.0 if diff == 0 else _PCT
    return round(diff / base * _PCT, _DEV_DIGITS)


def _sides(bars: Sequence[Bar1m]) -> tuple[float, float]:
    """实时桶的主动买、主动卖合计。"""
    return sum(bar.buy_base or 0.0 for bar in bars), sum(bar.sell_base or 0.0 for bar in bars)


def _skew_pct(bars: Sequence[Bar1m]) -> float:
    """买卖之差占合计的百分比；没有桶或没有成交时为 0。"""
    buy, sell = _sides(bars)
    return _dev_pct(abs(buy - sell), buy + sell)


def _overlap(bars: Sequence[Bar1m], flows: Mapping[int, MinuteFlow]) -> float | None:
    if not bars:
        return None
    ours = [flows.get(bar.open_ms, MinuteFlow()) for bar in bars]
    live_buy, live_sell = _sides(bars)
    diff = abs(sum(flow.buy_base for flow in ours) - live_buy) + abs(
        sum(flow.sell_base for flow in ours) - live_sell
    )
    return _dev_pct(diff, live_buy + live_sell)


def _volume(flow: MinuteFlow) -> float:
    return flow.buy_base + flow.sell_base


def _against_bars(
    bars: Sequence[Bar1m], flows: Mapping[int, MinuteFlow], max_dev_pct: float
) -> tuple[int, tuple[int, ...]]:
    """逐分钟与 1m K 线的成交量比，返回比了几分钟、哪几分钟对不上。

    两边都没有成交的分钟不算在内：错的数据也能对上它们。
    """
    pairs = [(bar, _volume(flows.get(bar.open_ms, MinuteFlow()))) for bar in bars]
    traded = [(bar, got) for bar, got in pairs if bar.vol_base > 0 or got > 0]
    odd = tuple(
        bar.open_ms
        for bar, got in traded
        if _dev_pct(abs(got - bar.vol_base), bar.vol_base) > max_dev_pct
    )
    return len(traded), odd


def _split_live(
    bars: Sequence[Bar1m], filled: Sequence[Window], max_dev_pct: float
) -> tuple[tuple[Bar1m, ...], tuple[int, ...]]:
    """实时完整桶分成两份：能当尺子的；与自己那根 K 线对不上、不能用的（只给分钟）。"""
    live = [
        bar
        for bar in bars
        if bar.buy_base is not None and not any(bar.open_ms in done for done in filled)
    ]
    _, untrusted = _against_bars(
        live,
        {bar.open_ms: MinuteFlow(bar.buy_base or 0.0, bar.sell_base or 0.0) for bar in live},
        max_dev_pct,
    )
    return tuple(bar for bar in live if bar.open_ms not in untrusted), untrusted


def check_flows(
    bars: Sequence[Bar1m],
    flows: Mapping[int, MinuteFlow],
    window: Window,
    filled: Sequence[Window],
    policy: FillPolicy,
) -> FillCheck:
    """拿补回的逐分钟量与两把尺子比：附近的实时完整桶、交易所自己的 1m K 线。

    成交编号连续，补回的就一笔不少；K 线只用来发现「整批取错了」。所以与 K 线逐分钟比、按对不上的
    分钟占多少来判断，不比合计：合计会让一根不准的 K 线否掉半小时好数据，一多一少又会互相抵消。

    Args:
        bars: `window` 连同两侧余量的 1m 条，已并入可用的成交流桶。
        flows: 补回的逐分钟量；不在里面的分钟就是一笔也没有。
        filled: 以前补过的时段；其中的桶不是实时流写的，不能拿来互相印证。
    """
    targets = tuple(bar for bar in bars if bar.buy_base is None and bar.open_ms in window)
    trusted, untrusted = _split_live(bars, filled, policy.max_dev_pct)
    overlap_dev = _overlap(trusted, flows)
    live_ok = overlap_dev is None or overlap_dev <= policy.max_dev_pct
    compared, odd = _against_bars(bars, flows, policy.max_dev_pct)
    got = sum(_volume(flows.get(bar.open_ms, MinuteFlow())) for bar in targets)
    expected = sum(bar.vol_base for bar in targets)
    return FillCheck(
        targets=tuple(bar.open_ms for bar in targets),
        overlap_minutes=len(trusted),
        overlap_dev_pct=overlap_dev,
        volume_dev_pct=_dev_pct(abs(got - expected), expected),
        compared_minutes=compared,
        odd_minutes=odd,
        untrusted=untrusted,
        live_ok=live_ok,
        proves_source=live_ok and _skew_pct(trusted) > policy.max_dev_pct,
        ok=live_ok and _dev_pct(len(odd), compared) <= policy.max_odd_pct,
    )
