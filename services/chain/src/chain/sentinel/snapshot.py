"""哨兵规则看到的快照 `ChainSnapshot`（规格第 10 节，地基阶段定稿）。

引擎只给规则「本轮 + 上一轮」两份快照；跨多轮的条件（连续几轮、持续多久）由运行时累计成下面的
计数 / 起始时刻字段（存 `calc_states`，重启不丢），规则本身无状态。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from chain.domain import BigTradeCell, SourceHealth
from contract import CexPositionsBlock, HlPositionsBlock, LiqEstBlock

__all__ = [
    "CHAIN_DATA_KINDS",
    "BigTradeWindow",
    "ChainDataKind",
    "ChainSnapshot",
    "available_kinds",
]

ChainDataKind = Literal["hl", "cex", "liq_est", "big_trades", "health"]
"""规则声明自己需要的数据种类（`RuleSpec.needs`），缺任一种时引擎跳过该规则。"""
CHAIN_DATA_KINDS: tuple[ChainDataKind, ...] = ("hl", "cex", "liq_est", "big_trades", "health")


@dataclass(frozen=True, slots=True)
class BigTradeWindow:
    """最近一个已经收完的大额成交窗口 `[start_ms, end_ms)`，两端对齐 UTC。

    Attributes:
        cells: 窗口内的全部单元（不分档位），升序；断线期间的成交看不到，合计只会偏小。
    """

    start_ms: int
    end_ms: int
    cells: tuple[BigTradeCell, ...]


@dataclass(frozen=True, slots=True)
class ChainSnapshot:
    """一轮计算之后的快照。只由契约载荷与少量原始读数组成，不含计算器的内部类型。

    Attributes:
        now_ms: 本轮时刻。
        hl, cex, liq_est: 本轮的块；没有产出为 None。`cex` / `liq_est` 每 5 分钟才重算一次，
            没有重算的轮次沿用最近一份：规则靠两轮对比发现变化，中间填 None 会让它们永远不触发。
        big_trades_window: 最近一个收完的大额成交窗口；在下一个收完之前，每一轮都是同一个。
        health: 全部数据源的健康状况。
        magnet_label_rounds: 当前磁力标签已经连续成立了几轮（含本轮）；磁力为 null 时为 0。
        coverage_low_since_ms: 覆盖率从何时起低于哨兵规则的 `coverage_min_pct`；不低为 None。
        leaderboard_last_ok_ms: 排行榜最近一次成功的时刻；从未成功时是运行时开始等它的时刻，运行时
            自己中断过（睡眠、停机）的是恢复的时刻，HL 停用为 None。
        marketdb_bad_since_ms: 只读市场库从何时起异常；正常或没有配置为 None。
        hl_429_10m: 近 10 分钟收到的 HL 429 次数。
    """

    now_ms: int
    hl: HlPositionsBlock | None
    cex: CexPositionsBlock | None
    liq_est: LiqEstBlock | None
    big_trades_window: BigTradeWindow
    health: tuple[SourceHealth, ...]
    magnet_label_rounds: int
    coverage_low_since_ms: int | None
    leaderboard_last_ok_ms: int | None
    marketdb_bad_since_ms: int | None
    hl_429_10m: int


def available_kinds(snapshot: ChainSnapshot) -> frozenset[ChainDataKind]:
    """本轮有哪些数据可用：三个块看有没有产出；大额成交与健康状况恒可用（没有即为空）。"""
    present: dict[ChainDataKind, bool] = {
        "hl": snapshot.hl is not None,
        "cex": snapshot.cex is not None,
        "liq_est": snapshot.liq_est is not None,
        "big_trades": True,
        "health": True,
    }
    return frozenset(kind for kind, ok in present.items() if ok)
