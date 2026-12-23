"""规则 `chain_data_health`：覆盖率、HL 限流、排行榜、只读市场库的持续异常（规格第 10 节）。"""

from __future__ import annotations

from collections.abc import Callable
from typing import Final

from chain.domain import SRC_HL_INFO, SRC_HL_LEADERBOARD, SRC_MARKET_DB
from chain.sentinel.snapshot import ChainSnapshot
from chain.sentinel.texts import fmt_share, fmt_utc
from sentinelkit import Candidate, RuleCfg

__all__ = ["chain_data_health"]

RULE_ID = "chain_data_health"
_MINUTE_MS: Final = 60_000
_HOUR_MS: Final = 3_600_000
type _Kv = tuple[tuple[str, str], ...]


def _candidate(
    key: str, title: str, lines: tuple[str, ...], kv: _Kv, rule_cfg: RuleCfg
) -> Candidate:
    return Candidate(RULE_ID, 0, rule_cfg.severity, title, lines, kv, f"{RULE_ID}:{key}")


def _coverage(snapshot: ChainSnapshot, rule_cfg: RuleCfg) -> Candidate | None:
    since_ms = snapshot.coverage_low_since_ms
    if since_ms is None:
        return None
    low_ms = snapshot.now_ms - since_ms
    if low_ms < rule_cfg.param("coverage_low_min") * _MINUTE_MS:
        return None
    limit = f"{rule_cfg.param('coverage_min_pct'):g}%"
    pct = fmt_share(None if snapshot.hl is None else snapshot.hl.coverage.pct, 1)
    minutes = f"{low_ms // _MINUTE_MS} 分钟"
    return _candidate(
        "coverage",
        f"HL 持仓覆盖率低于 {limit}",
        (
            f"当前覆盖率 {pct}，已持续 {minutes}低于 {limit}",
            "清算地图、成本带与清算磁力的代表性下降，恢复前留意卡片上的覆盖率",
        ),
        (("覆盖率", pct), ("触发线", limit), ("已持续", minutes), ("开始于", fmt_utc(since_ms))),
        rule_cfg,
    )


def _rate_limited(snapshot: ChainSnapshot, rule_cfg: RuleCfg) -> Candidate | None:
    count = snapshot.hl_429_10m
    if count < rule_cfg.param("hl_429_min_count"):
        return None
    return _candidate(
        "hl_429",
        "HL 接口触发限流",
        (
            f"近 10 分钟收到 {count} 次 429，请求已自动暂停并降速",
            "降速期间持仓刷新变慢；反复出现时检查是否有别的程序共用同一出口 IP",
        ),
        (("数据源", SRC_HL_INFO), ("近 10 分钟次数", str(count))),
        rule_cfg,
    )


def _leaderboard(snapshot: ChainSnapshot, rule_cfg: RuleCfg) -> Candidate | None:
    last_ms = snapshot.leaderboard_last_ok_ms
    if last_ms is None or (
        snapshot.now_ms - last_ms < rule_cfg.param("leaderboard_max_age_h") * _HOUR_MS
    ):
        return None
    hours = f"{(snapshot.now_ms - last_ms) // _HOUR_MS} 小时"
    return _candidate(
        "leaderboard",
        "HL 排行榜长时间取不到",
        (
            f"已有 {hours}没有成功取到排行榜，自 {fmt_utc(last_ms)} 起",
            "新地址的发现只剩成交流；这个文件没有官方文档，路径或格式可能已变",
        ),
        (("数据源", SRC_HL_LEADERBOARD), ("已中断", hours), ("开始于", fmt_utc(last_ms))),
        rule_cfg,
    )


def _market_db(snapshot: ChainSnapshot, rule_cfg: RuleCfg) -> Candidate | None:
    since_ms = snapshot.marketdb_bad_since_ms
    if since_ms is None:
        return None
    bad_ms = snapshot.now_ms - since_ms
    if bad_ms <= rule_cfg.param("marketdb_bad_min") * _MINUTE_MS:
        return None
    minutes = f"{bad_ms // _MINUTE_MS} 分钟"
    return _candidate(
        "market_db",
        "只读市场库异常",
        (
            f"已持续 {minutes}不可用或没有新的行情条，自 {fmt_utc(since_ms)} 起",
            "CEX 估算批次、清算估算带与全景图会停在最近一次的结果；HL 持仓层不受影响",
        ),
        (("数据源", SRC_MARKET_DB), ("已持续", minutes), ("开始于", fmt_utc(since_ms))),
        rule_cfg,
    )


_CHECKS: Final[tuple[Callable[[ChainSnapshot, RuleCfg], Candidate | None], ...]] = (
    _coverage,
    _rate_limited,
    _leaderboard,
    _market_db,
)


def chain_data_health(
    snapshot: ChainSnapshot, prev_snapshot: ChainSnapshot | None, rule_cfg: RuleCfg
) -> list[Candidate]:
    """四项数据健康检查，各自**刚越过触发线的那一轮**出一条，持续异常期间不重复。

    - `coverage`：覆盖率低于 `coverage_min_pct` 已满 `coverage_low_min` 分钟；
    - `hl_429`：近 10 分钟的 429 不少于 `hl_429_min_count` 次；
    - `leaderboard`：距最近一次成功已满 `leaderboard_max_age_h` 小时；从未成功过的由运行时换成
      开始等待的时刻，快照里仍为 None（HL 停用）时不判；
    - `market_db`：只读市场库异常超过 `marketdb_bad_min` 分钟。

    起始时刻由运行时累计在快照里（重启不丢）；没有上一轮时不知道是不是「刚越线」，不出。
    文案不转述原始报错。dir 恒为 0，不带现价。dedup_key：`chain_data_health:{检查项}`，
    恢复后又很快复发的由去重期压住。
    """
    if prev_snapshot is None:
        return []
    found = [(check(snapshot, rule_cfg), check(prev_snapshot, rule_cfg)) for check in _CHECKS]
    return [now for now, before in found if now is not None and before is None]
