"""规则 `data_health`：数据源持续异常（P2 规格 4.3）。"""

from __future__ import annotations

from typing import Final

from market.domain import SourceHealth
from market.sentinel.rules._shared import MINUTE_MS, fmt_age
from market.sentinel.types import Candidate, RuleCfg, Snapshot

__all__ = ["data_health"]

RULE_ID = "data_health"
_IN_MINUTES_BELOW: Final = 120
"""中断时长不足这么多分钟写分钟，否则写小时 / 天。"""


def _outage(length_ms: int) -> str:
    """中断时长的写法（向下取整，不把 5 分 59 秒说成 6 分钟）。例：6 分钟、3 小时。"""
    minutes = length_ms // MINUTE_MS
    return f"{minutes} 分钟" if minutes < _IN_MINUTES_BELOW else fmt_age(length_ms)


def _candidate(
    entry: SourceHealth, down_ms: int, snapshot: Snapshot, rule_cfg: RuleCfg
) -> Candidate:
    outage, limit = _outage(down_ms), f"{rule_cfg.param('down_min'):.0f} 分钟"
    return Candidate(
        rule_id=RULE_ID,
        dir=0,
        severity=rule_cfg.severity,
        title=f"数据源 {entry.source} 异常",
        lines=(
            f"{entry.source} 已 {outage}没有成功响应（触发线 {limit}）",
            "依赖它的读数可能滞后或缺失，恢复前留意相关面板的时效",
        ),
        kv=(("数据源", entry.source), ("已中断", outage), ("触发线", limit)),
        dedup_key=f"{RULE_ID}:{entry.source}",
        price=snapshot.price,
    )


def _down_ms(entry: SourceHealth, snapshot: Snapshot, limit_ms: int) -> int | None:
    """这个源到这份快照时已中断多久；没断、从未成功过、或还没超过触发线返回 None。

    自己睡着的那段没有人去取，不算中断：从最近一次成功与恢复运行的那一轮里较晚的算起。
    """
    if entry.ok or entry.last_ok_ms is None:
        return None
    down_ms = snapshot.ts_ms - max(entry.last_ok_ms, snapshot.health_since_ms or 0)
    return down_ms if down_ms > limit_ms else None


def data_health(
    snapshot: Snapshot, prev_snapshot: Snapshot | None, rule_cfg: RuleCfg
) -> list[Candidate]:
    """数据源异常：某个 `health` 条目 `ok=false` 且已中断超过 `down_min` 分钟（从哪算起见
    `_down_ms`；`last_ok_ms` 为 None 的不判——从未成功过说明还在启动）。

    **边沿触发**（规格 4.3「由正常变异常超过 5 分钟」，评审 S-10）：只在上一轮这个源还不算
    中断（正常、未满 `down_min`、或上一轮没有它）而这一轮超过触发线时出；持续异常期间不重复，
    恢复之后再次中断才重报。没有上一轮（进程刚起）时无从判断「刚越线」，不出。去重期仍保留，
    用来压断断续续的抖动。

    严重度取规则文件（info），不按情形升降；规则文件里 `notify=false`（只进事件流，不推外部
    渠道）。文案只写数据源名与中断时长，不转述原始错误文本。dedup_key：`data_health:{source}`。
    """
    if prev_snapshot is None:
        return []
    limit_ms = round(rule_cfg.param("down_min") * MINUTE_MS)
    already = {
        entry.source
        for entry in prev_snapshot.health
        if _down_ms(entry, prev_snapshot, limit_ms) is not None
    }
    found: list[Candidate] = []
    for entry in snapshot.health:
        down_ms = _down_ms(entry, snapshot, limit_ms)
        if down_ms is not None and entry.source not in already:
            found.append(_candidate(entry, down_ms, snapshot, rule_cfg))
    return found
