"""规则 `hl_smart_adjust`：带标签或鲸标记的地址加仓 / 减仓（P6 规格 4.2）。

一个大户一天能加减几十次，所以门槛更高、冷却更长，且只进页面不外推；单独成一条规则，才能与
`hl_smart_move` 各用各的门槛与冷却。
"""

from __future__ import annotations

from typing import Final

from chain.sentinel.rules._smart import event_dir, news, to_candidate
from chain.sentinel.snapshot import ChainSnapshot
from contract import Dir3, MoveAction
from sentinelkit import Candidate, RuleCfg

__all__ = ["hl_smart_adjust"]

RULE_ID = "hl_smart_adjust"
_ACTIONS: Final[frozenset[MoveAction]] = frozenset({"add", "reduce"})
"""持仓方向不变、只是变多变少的两种动作。"""
_DIRS: Final[tuple[Dir3, ...]] = (1, -1)


def hl_smart_adjust(
    snapshot: ChainSnapshot, prev_snapshot: ChainSnapshot | None, rule_cfg: RuleCfg
) -> list[Candidate]:
    """同一批地址加仓、减仓；是不是本轮的新消息与 `hl_smart_move` 同一口径。

    同一轮同一方向只出变动金额最大的一笔，其余在文案里带一句；再配合规则文件里按方向的冷却，每小时
    最多两条（多空各一；迟到的只作记录，不占这个名额）。冷却期内的不补报，逐笔看动向列表。

    dir：加多、减空为 1，加空、减多为 -1。dedup_key：`hl_smart_adjust:{事件 id}`。
    """
    if snapshot.hl is None:
        return []
    fresh = news(snapshot, prev_snapshot, rule_cfg, _ACTIONS)
    out: list[Candidate] = []
    for direction in _DIRS:
        same = [event for event in fresh if event_dir(event) == direction]
        if same:
            largest = min(same, key=lambda e: (-e.delta_usd_m, e.ts_ms, e.id))
            out.append(to_candidate(RULE_ID, largest, snapshot.hl, rule_cfg, len(same) - 1))
    return out
