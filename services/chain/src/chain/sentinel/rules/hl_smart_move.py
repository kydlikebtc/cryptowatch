"""规则 `hl_smart_move`：带标签或鲸标记的地址开仓 / 反手 / 平仓（规格第 10 节，动作判定见 5.6）。"""

from __future__ import annotations

from typing import Final

from chain.sentinel.rules._smart import news, to_candidate
from chain.sentinel.snapshot import ChainSnapshot
from contract import MoveAction
from sentinelkit import Candidate, RuleCfg

__all__ = ["hl_smart_move"]

RULE_ID = "hl_smart_move"
_ACTIONS: Final[frozenset[MoveAction]] = frozenset({"open", "flip", "close"})
"""加仓与减仓频繁得多，由 `hl_smart_adjust` 用更高的门槛另报。"""


def hl_smart_move(
    snapshot: ChainSnapshot, prev_snapshot: ChainSnapshot | None, rule_cfg: RuleCfg
) -> list[Candidate]:
    """常盈利 / 常亏损地址或鲸鱼开仓、反手、平仓，变动名义额 ≥ `min_usd` 且已被轮询确认。

    只报**本轮才够格**的，见 `_smart.news`。dir：开多、反手做多、平空为 1，相反为 -1。
    dedup_key：`hl_smart_move:{事件 id}`，确认前后不变。
    """
    if snapshot.hl is None:
        return []
    return [
        to_candidate(RULE_ID, event, snapshot.hl, rule_cfg)
        for event in news(snapshot, prev_snapshot, rule_cfg, _ACTIONS)
    ]
