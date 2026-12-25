"""sentinels 样例里箱体、拐点、期权以外的原始数字，以及一条事件的组装。

单独成表是为了让市场服务的对拍测试能用同一组数字去喂真实规则。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

from contract.macro import MacroEvent
from contract.range import Dir3
from contract.samples import structure_data as sd
from contract.samples.chain_path import MINUTE_MS, MINUTES, PathBar, path_bars
from contract.samples.data import GENERATED_MS
from contract.sentinels import SentinelCat, SentinelEvent, Severity, sentinel_event_id

HOUR_MS: Final = 3_600_000
DAY_MS: Final = 86_400_000


@dataclass(frozen=True, slots=True)
class TrapSeed:
    """套单的持仓与主动净量，以及被套后的现货跟随强度。"""

    oi_delta: float = 1_850.0
    oi_p90: float = 1_420.0
    net: float = 612.0
    strength_ratio: float = 0.42


@dataclass(frozen=True, slots=True)
class DivergenceSeed:
    """背离的两个极值；第二个极值的价位与出现时刻在 `structure_data.DIVERGENCE`。"""

    first_ago_h: float = 39.0
    first_px: float = 98_420.0
    first_cvd: float = 1_180.0
    second_cvd: float = 640.0
    vol_rel: float = 0.82


@dataclass(frozen=True, slots=True)
class LiqBurstSeed:
    """5 分钟窗口的强平额与两条基线（同长度窗口的均值），美元。"""

    long_usd: float = 16_900_000.0
    short_usd: float = 1_500_000.0
    base_7d_usd: float = 4_000_000.0
    base_30d_usd: float = 3_600_000.0


@dataclass(frozen=True, slots=True)
class PriceSpikeSeed:
    """一根 15 分钟条：起止价与它对近 7 / 30 日同时段的量能倍数。"""

    start_px: float = 97_608.0
    end_px: float = 96_710.0
    vol_7d: float = 3.1
    vol_30d: float = 3.4


@dataclass(frozen=True, slots=True)
class OnchainLossSeed:
    """一个数据日的已实现亏损，以及它相对此前 90 天的位置。"""

    day_ms: int = GENERATED_MS // DAY_MS * DAY_MS - 2 * DAY_MS
    value_usd: float = 1_240_000_000.0
    mean_usd: float = 480_000_000.0
    below_n: int = 88
    base_n: int = 90


TRAP: Final = TrapSeed()
DIVERGENCE: Final = DivergenceSeed()
LIQ_BURST: Final = LiqBurstSeed()
PRICE_SPIKE: Final = PriceSpikeSeed()
ONCHAIN_LOSS: Final = OnchainLossSeed()
ATR_1H: Final = 408.0
MAXPAIN_EXPIRY: Final[str] = "2026-12-25"
MAXPAIN_OI_24H_AGO: Final = 127_926.0
OUTAGE: Final = ("deribit.rest", 5)
"""（数据源, 已中断的分钟数）。"""

BOX_FORMED_AGO_H: Final = 30.0
"""当前 4H 箱体是多久之前成立的；更早的时候还在等新箱体。"""
FORMING_MEDIAN_H: Final = 36.0
"""「箱体形成中」这一阶段的历史中位时长。"""

RELEASE_AGO_MIN: Final = 1_230
SETTLE_MIN: Final = 15
RELEASE_VOL_30D: Final = 2.4
RELEASE: Final = MacroEvent(
    id="cpi-2026-12-18", kind="cpi", title="消费者价格指数",
    ts_ms=GENERATED_MS - RELEASE_AGO_MIN * MINUTE_MS, importance="high", tentative=False,
    verified=True, verified_ms=GENERATED_MS - (RELEASE_AGO_MIN + 270) * MINUTE_MS,
    source="美国劳工统计局",
)  # fmt: skip
"""时刻只是样例，不是核对过的官方日程。"""


def release_bars() -> tuple[PathBar, ...]:
    """样例行情里公布之后的 15 根 1 分钟条。"""
    start = MINUTES - RELEASE_AGO_MIN
    return path_bars()[start : start + SETTLE_MIN]


@dataclass(frozen=True, slots=True)
class SentinelSeed:
    """一条事件的全部内容，只差去重键与时刻推出的 `id`；上下文行由时刻与现价推出。"""

    ago_h: float
    cat: SentinelCat
    rule_id: str
    dir: Dir3
    severity: Severity
    price: float
    title: str
    lines: tuple[str, ...]
    kv: tuple[tuple[str, str], ...]
    key: str
    rule_version: str = sd.SENTINEL_RULE_VERSION


def context_of(ago_h: float, price: float) -> str:
    """那一刻的上下文行：在不在 4H 箱体内、现价相对箱内价值区的位置。"""
    if ago_h > BOX_FORMED_AGO_H:
        return f"4H 暂无箱体，已等待 {int(sd.PREV_BOX_4H[1] - ago_h)} 小时"
    *_, vah, val = sd.BOX_4H
    where = "上方" if price > vah else "下方" if price < val else "内"
    return f"4H 箱体内，现价在价值区{where}"


def seed_event(seed: SentinelSeed) -> SentinelEvent:
    """种子 → 事件。"""
    ts_ms = GENERATED_MS - round(seed.ago_h * HOUR_MS)
    dedup_key = f"{seed.rule_id}:{seed.key}"
    return SentinelEvent(
        id=sentinel_event_id(dedup_key, ts_ms),
        ts_ms=ts_ms,
        cat=seed.cat,
        rule_id=seed.rule_id,
        rule_version=seed.rule_version,
        dir=seed.dir,
        severity=seed.severity,
        price=seed.price,
        title=seed.title,
        lines=seed.lines,
        context=context_of(seed.ago_h, seed.price),
        kv=seed.kv,
        dedup_key=dedup_key,
    )
