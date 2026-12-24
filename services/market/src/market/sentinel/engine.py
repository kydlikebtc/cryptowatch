"""哨兵引擎核心（P2 规格 4.2；签名在地基阶段定稿）。

实现在 `sentinelkit.engine` 与 `sentinelkit.block`（对快照类型参数化，各服务共用）；本模块把它们定在
market 的 `Snapshot` 与本服务的全部规则（`full_registry()`）上，签名与行为不变。规则分两组、各有
自己的规则文件（`sentinels_v1.json`、`macro_sentinels_v1.json`），每组各调一次，事件带该组的版本。

全部是纯函数：不碰时钟（时刻由参数传入）、网络、库；状态（近期事件）显式传入，产出的事件由
运行时落库（`Store.insert_sentinel_events`）后在下一轮再作为 `recent_events` 传回来。
日志事件（`sentinel_*`）的清单见 `sentinelkit.engine`。
"""

from __future__ import annotations

from collections.abc import Sequence

from contract import SentinelEvent
from market.sentinel.macro_registry import full_registry
from market.sentinel.registry import Registry
from market.sentinel.types import Candidate, EngineCfg, Snapshot
from sentinelkit import engine as kit
from sentinelkit.block import build_sentinels_block, sort_events

__all__ = ["build_sentinels_block", "evaluate_rules", "run", "sort_events"]


def evaluate_rules(
    snapshot: Snapshot, prev_snapshot: Snapshot | None, cfg: EngineCfg, registry: Registry
) -> list[Candidate]:
    """按注册顺序对 `registry.runnable(snapshot.available)` 里启用的规则求值，汇总候选。

    停用、没有配置、抛异常的规则与不合约定的候选怎么处理，见 `sentinelkit.engine.evaluate_rules`。

    Returns:
        候选列表，顺序 = 规则注册顺序 × 规则内部顺序（确定性的）。
    """
    return kit.evaluate_rules(
        snapshot,
        prev_snapshot,
        cfg,
        registry,
        ts_ms=snapshot.ts_ms,
        available=snapshot.available,
    )


def run(
    candidates: Sequence[Candidate],
    recent_events: Sequence[SentinelEvent],
    now_ms: int,
    cfg: EngineCfg,
    *,
    context: str | None = None,
) -> list[SentinelEvent]:
    """把候选变成本轮要发出的事件：去重、按规则冷却、总量限制、附加上下文行。

    处理顺序与边界见 `sentinelkit.engine.run`；规则类别取自 `full_registry()` 里的注册信息。

    Args:
        candidates: 本轮候选，`evaluate_rules` 的输出。
        recent_events: 近期已落库的事件（至少覆盖 `engine.recent_window_h`），顺序不限。
        now_ms: 本轮时刻。
        cfg: 引擎与规则配置。
        context: 本轮的上下文行（`context.context_line(snapshot)`）；没有为 None。

    Returns:
        本轮新事件，按候选原顺序。不含任何 `recent_events` 里的事件。
    """
    if not candidates:  # 没有候选就不必装配注册表（回放里绝大多数轮次都是这样）
        return []
    return kit.run(candidates, recent_events, now_ms, cfg, full_registry(), context=context)
