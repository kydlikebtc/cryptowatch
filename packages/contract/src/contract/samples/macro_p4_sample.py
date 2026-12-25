"""P4 样例：macro 块的已接入态。覆盖新鲜、过期、未接入三种条目与经济日历。"""

from __future__ import annotations

from typing import Final

from contract.macro import MacroBlock, MacroEvent, MacroItem
from contract.samples.data import GENERATED_MS
from contract.samples.terminal import build_macro_block

_HOUR_MS: Final = 3_600_000
_DAY_START_MS: Final = GENERATED_MS - GENERATED_MS % (24 * _HOUR_MS)
_CHAIN_ATTRIBUTION: Final = "链上数据：Bitview，CC BY 4.0"
_CHAIN_NOTE: Final = "上一个完整 UTC 日"
_VERIFIED_MS: Final = GENERATED_MS - 7 * _HOUR_MS

_EVENTS: Final = (
    MacroEvent(
        id="pce-2026-12-23", kind="pce", title="个人消费支出价格指数", ts_ms=1_798_032_600_000,
        importance="high", tentative=False, verified=True, verified_ms=_VERIFIED_MS,
        source="美国经济分析局",
    ),
    MacroEvent(
        id="nfp-2027-01-08", kind="nfp", title="非农就业", ts_ms=1_799_415_000_000,
        importance="high", tentative=False, verified=False, verified_ms=None,
        source="美国劳工统计局",
    ),
    MacroEvent(
        id="fomc-2027-01-27", kind="fomc", title="议息会议声明", ts_ms=1_801_076_400_000,
        importance="high", tentative=True, verified=True, verified_ms=_VERIFIED_MS,
        source="美联储",
    ),
)  # fmt: skip
"""时刻只是样例，不是核对过的官方日程；业务代码的日历只来自在线日程与带核对时刻的兜底表。"""


def _connected() -> dict[str, MacroItem]:
    next_h = round((_EVENTS[0].ts_ms - GENERATED_MS) / _HOUR_MS, 1)
    items = (
        MacroItem(
            id="onchain_pnl", title="链上净实现盈亏", available=True, reason=None, value=0.684,
            unit="usd_bn", change_7d_pct=None, as_of_ms=_DAY_START_MS, source="Bitview",
            kv=(("近 7 日合计", "+31.2 亿美元"), ("90 日分位", "71%")), note=_CHAIN_NOTE,
            attribution=_CHAIN_ATTRIBUTION,
        ),
        MacroItem(
            id="onchain_cdd", title="休眠币 CDD", available=True, reason=None, value=8.42,
            unit="coin_days_m", change_7d_pct=None, as_of_ms=_DAY_START_MS - 24 * _HOUR_MS,
            source="Bitview", kv=(("近 7 日合计", "61.3 百万币天"), ("90 日分位", "44%")),
            note=_CHAIN_NOTE, attribution=_CHAIN_ATTRIBUTION, stale=True,
        ),
        MacroItem(
            id="econ_calendar", title="下一重要宏观事件", available=True, reason=None,
            value=next_h, unit="h", change_7d_pct=None, as_of_ms=_VERIFIED_MS,
            source="美国经济分析局", kv=(("事件", _EVENTS[0].title),), note="部分日程未校验",
        ),
        MacroItem(
            id="nasdaq", title="纳指 100 代理（QQQ）", available=True, reason=None, value=612.35,
            unit="usd", change_7d_pct=1.27, as_of_ms=GENERATED_MS, source="币安",
            note="币安 QQQUSDT 永续，非纳斯达克官方行情；周末与休市时段的读数来自永续盘口",
        ),
    )  # fmt: skip
    return {item.id: item for item in items}


_REASONS: Final = {
    "etf_flow": "未接入：没有可向订阅用户展示的免费来源",
    "kalshi_fed": "未接入：待数据授权",
}


def build_macro_p4_block() -> MacroBlock:
    """样例 macro 块 payload（P4 已接入）：条目集合与顺序同 P1 样例。"""
    connected = _connected()
    items = tuple(
        connected.get(item.id)
        or item.model_copy(update={"reason": _REASONS.get(item.id, item.reason)})
        for item in build_macro_block().items
    )
    return MacroBlock(items=items, events=_EVENTS)
