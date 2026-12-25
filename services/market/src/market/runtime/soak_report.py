"""长稳跑（`market.runtime.soak`）的统计、预算判断与报告文字。纯函数，不碰库也不看时钟。

判断只看三件事：每一轮都算成并发出去了；耗时与峰值内存没超预算；有没有哪一轮慢到赶不上主周期。
头一轮要重建结构状态，线上那一步在后台做、每次启动只有一回，所以单列，不混进每轮的中位数。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from statistics import median
from typing import Any, Final

__all__ = ["Budget", "RoundStat", "SoakReport", "percentile", "render"]

TARGET_CORES: Final = 2
TARGET_MEMORY_MB: Final = 4096
_SHOWN_SLOW: Final = 3


@dataclass(frozen=True, slots=True)
class RoundStat:
    """一轮的读数。

    Attributes:
        at_ms: 这一轮的模拟时刻。
        wall_s / cpu_s: 走完一轮用的时间；其间全进程（含工作线程）占用的 CPU 时间。
        rss_mb: 走完时的常驻内存；读不到为 None。
        blocks: 发布了几个块。
        failed: 没算成的块；published: 是否全部发布成功。
        stages: 各步耗时，秒。
    """

    at_ms: int
    wall_s: float
    cpu_s: float
    rss_mb: float | None
    blocks: int
    failed: tuple[str, ...]
    published: bool
    stages: Mapping[str, float]

    @property
    def ok(self) -> bool:
        return self.published and not self.failed and self.blocks > 0


@dataclass(frozen=True, slots=True)
class Budget:
    """预算与折算。

    Attributes:
        median_s: 每轮耗时中位数的上限。
        peak_mb: 峰值常驻内存的上限。
        cycle_s: 主周期；一轮比它还久就赶不上下一轮。
        slowdown: 目标机单核比跑测试的机器慢几倍；拿本机的读数乘上它再去比。
    """

    median_s: float = 10.0
    peak_mb: float = 1536.0
    cycle_s: float = 60.0
    slowdown: float = 3.0


def percentile(values: Sequence[float], pct: float) -> float:
    """最近秩法的分位数：结果一定是真实出现过的某一轮。

    Raises:
        ValueError: 没有数，或分位不在 (0, 100]。
    """
    if not values or not 0 < pct <= 100:
        raise ValueError("没有数，或分位不在 (0, 100]")
    rank = -(-len(values) * pct // 100)
    return sorted(values)[int(rank) - 1]


@dataclass(frozen=True, slots=True)
class SoakReport:
    """一次长稳跑的全部读数。

    Attributes:
        days: 库里有几天数据；history_days: 因子另有几天的长历史。
        rows: 各类灌了多少行。
        db_mb: 灌完时库文件多大。
        seed_s: 灌库用了多久。
        first: 头一轮（含结构状态整个重建）。
        rounds: 其余各轮，按先后。
        base_rss_mb: 开跑前（只装配好、还没读过库）的常驻内存；peak_rss_mb: 全程峰值。
        cores: 本机 CPU 核数。
    """

    days: int
    history_days: int
    rows: Mapping[str, int]
    db_mb: float
    seed_s: float
    first: RoundStat
    rounds: tuple[RoundStat, ...]
    base_rss_mb: float | None
    peak_rss_mb: float | None
    cores: int | None
    budget: Budget

    # ------------------------------------------------------------ 统计
    @property
    def median_s(self) -> float:
        return median(item.wall_s for item in self.rounds)

    @property
    def p95_s(self) -> float:
        return percentile([item.wall_s for item in self.rounds], 95)

    def slowest(self, count: int = 1) -> tuple[RoundStat, ...]:
        """最慢的几轮，从慢到快。"""
        return tuple(sorted(self.rounds, key=lambda item: -item.wall_s)[:count])

    @property
    def max_s(self) -> float:
        return self.slowest()[0].wall_s

    @property
    def cpu_s(self) -> float:
        """每轮平均占用的 CPU 时间。"""
        return sum(item.cpu_s for item in self.rounds) / len(self.rounds)

    def stage_medians(self) -> dict[str, float]:
        """各步耗时的中位数，从慢到快。"""
        names = {name for item in self.rounds for name in item.stages}
        found = {name: median(r.stages.get(name, 0.0) for r in self.rounds) for name in names}
        return dict(sorted(found.items(), key=lambda pair: -pair[1]))

    # ------------------------------------------------------------ 判断
    def problems(self) -> tuple[str, ...]:
        """哪里不合格；全部合格为空。内存读不到也算不合格：没量到不等于没超。"""
        budget, times = self.budget, self.budget.slowdown
        found: list[str] = []
        bad = [item for item in (self.first, *self.rounds) if not item.ok]
        if bad:
            names = sorted({name for item in bad for name in item.failed})
            found.append(f"{len(bad)} 轮没有全部算成并发布（没算成的块: {names or '无'}）")
        if self.median_s * times > budget.median_s:
            found.append(f"折算后每轮中位数超过 {budget.median_s:g} 秒")
        if self.max_s * times > budget.cycle_s:
            found.append(f"折算后最慢的一轮超过主周期 {budget.cycle_s:g} 秒")
        if self.peak_rss_mb is None:
            found.append("读不到本进程的内存")
        elif self.peak_rss_mb > budget.peak_mb:
            found.append(f"峰值内存超过 {budget.peak_mb:g} MB")
        return tuple(found)

    def as_dict(self) -> dict[str, Any]:
        """机器可读的一份；键名稳定，供脚本比较前后两次。"""
        return {
            "days": self.days, "history_days": self.history_days, "rows": dict(self.rows),
            "db_mb": round(self.db_mb, 1), "seed_s": round(self.seed_s, 1),
            "rounds": len(self.rounds), "cores": self.cores,
            "first_round_s": round(self.first.wall_s, 2),
            "round_s": [round(item.wall_s, 3) for item in self.rounds],
            "median_s": round(self.median_s, 3), "p95_s": round(self.p95_s, 3),
            "max_s": round(self.max_s, 3), "cpu_s": round(self.cpu_s, 3),
            "stages_s": {name: round(value, 3) for name, value in self.stage_medians().items()},
            "base_rss_mb": self.base_rss_mb, "peak_rss_mb": self.peak_rss_mb,
            "last_rss_mb": self.rounds[-1].rss_mb,
            "slowdown": self.budget.slowdown, "problems": list(self.problems()),
        }  # fmt: skip


def _mb(value: float | None) -> str:
    return "读不到" if value is None else f"{value:.0f} MB"


def _seconds(report: SoakReport) -> list[str]:
    times = report.budget.slowdown
    rows = (
        ("中位数", report.median_s), ("P95", report.p95_s), ("最慢", report.max_s),
        ("平均 CPU", report.cpu_s), ("头一轮（含状态重建）", report.first.wall_s),
    )  # fmt: skip
    return [f"  {name}: {value:.2f} 秒，折算后 {value * times:.2f} 秒" for name, value in rows]


def _slow_ones(report: SoakReport) -> str:
    """最慢的几轮各在什么时刻、慢在哪一步。"""
    found = []
    for item in report.slowest(_SHOWN_SLOW):
        at = datetime.fromtimestamp(item.at_ms / 1000, UTC)
        stage = max(item.stages, key=lambda name: item.stages[name], default="未知")
        found.append(f"{at:%H:%M} {item.wall_s:.2f}（{stage}）")
    return "、".join(found)


def _verdict(report: SoakReport) -> str:
    share = report.cpu_s * report.budget.slowdown / report.budget.cycle_s * 100
    machine = f"{TARGET_CORES} 核 {TARGET_MEMORY_MB // 1024} GB"
    problems = report.problems()
    if problems:
        return f"结论: {machine} 不够用，或这次没跑成：" + "；".join(problems)
    peak = report.peak_rss_mb or 0.0
    return (
        f"结论: {machine} 够用。行情服务折算后平均占一个核的 {share:.0f}%，"
        f"峰值内存占 {TARGET_MEMORY_MB // 1024} GB 的 {peak / TARGET_MEMORY_MB * 100:.0f}%"
    )


def render(report: SoakReport) -> str:
    """给人看的报告。"""
    total = sum(report.rows.values())
    rows = "、".join(f"{name} {count:,}" for name, count in sorted(report.rows.items()))
    stages = "、".join(f"{name} {value:.2f}" for name, value in report.stage_medians().items())
    lines = [
        f"行情库: {report.days} 天，另有 {report.history_days} 天的因子长历史；"
        f"{total:,} 行，{report.db_mb:.0f} MB，灌库 {report.seed_s:.0f} 秒",
        f"  {rows}",
        f"每轮耗时（{len(report.rounds)} 轮；"
        f"折算 = 目标机单核按慢 {report.budget.slowdown:g} 倍计）",
        *_seconds(report),
        f"  各步中位数，秒: {stages}",
        f"  最慢的几轮，秒: {_slow_ones(report)}",
        f"常驻内存: 开跑前 {_mb(report.base_rss_mb)}，最后一轮 {_mb(report.rounds[-1].rss_mb)}，"
        f"峰值 {_mb(report.peak_rss_mb)}",
        f"本机 CPU 核数: {report.cores or '读不到'}",
        _verdict(report),
        "没算进去: 与交易所之间的网络开销、三条常驻的 WebSocket 流、实时价推送、别的服务",
    ]
    return "\n".join(lines)
