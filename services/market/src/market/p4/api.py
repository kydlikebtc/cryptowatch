"""P4 运行时的类型与协议（规格 1.2）。任务与采集源的实现方只依赖这里，不依赖 `hooks.py`。

**写任务要知道的几件事**

- 任务跑在计算线程里，同步；抛出的异常由运行时接住、记日志、记进 `P4Outputs.failed`，
  不影响别的任务。
- 任务之间只通过 `P4Store` 的表传数据。固定顺序：面板 → 评分 → 疑似拐点 → 事后表现 → 宏观，
  前一个任务写进库的东西后一个任务当轮就能读到。
- 运行时每轮从零组装要发布的块，补丁不会留到下一轮：**做补丁的任务要每轮都打补丁**
  （`due` 恒为 True，重活按自己的游标判断该不该做，结果从库里或内存里取）。
- `extra` 只在算出新结果的那一轮给一次就够：没发布成功的由运行时留着，下一轮再带上。
- 到期判断要能扛重启：游标放 `P4Store.kv_get` / `kv_set`，键以任务名开头（如 `outcomes.cursor`）。
- 取数走 `AsOf(deps.reader, t, strict=True)`；`deps.market` 只用来读协议之外的东西
  （事件表、单根 1m 条）。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Any, Final, Protocol, runtime_checkable

from pydantic import BaseModel

from common.clock import Clock
from contract import SentinelEvent
from market.config import Settings
from market.p4.storage import P4Store
from market.ports import KlinesHtfSource, Store
from market.runtime.p2.step import StepOutput
from netkit import SourceHealth
from quant.series import SeriesReader

__all__ = [
    "EXTRA_BLOCKS",
    "NOTHING",
    "PATCHED_BLOCKS",
    "CycleCtx",
    "JobResult",
    "P4Deps",
    "P4Job",
    "P4Outputs",
    "P4Source",
    "SourceDeps",
]

PATCHED_BLOCKS: Final = frozenset({"range", "pivots", "macro"})
"""允许替换的 P1 / P2 块。"""
EXTRA_BLOCKS: Final = frozenset({"score", "sentinel_stats"})
"""P4 新增的块。"""


def _nothing() -> Mapping[str, Any]:
    return MappingProxyType({})


@dataclass(frozen=True, slots=True)
class CycleCtx:
    """一轮的上下文。

    Attributes:
        now_ms: 本轮时刻。
        blocks: 本轮将发布的块 payload（块名 → 模型）。没到周期而不发布的块不在里面；
            前面的任务打过的补丁已经体现在里面。
        step: P2 步进器这一步的输出（`range_*` 已补成交量分布）；P2 没准备好或整轮失败为 None。
        catching_up: 主机休眠或断网之后，P2 还在把错过的那一段补算回来。这时的 `step` 是一步
            跨过来的，不能当作整点那一刻的读数记下来；补算会把错过的整点交到补格信箱。
        new_events: 本轮新产生的哨兵事件。
    """

    now_ms: int
    blocks: Mapping[str, BaseModel]
    step: StepOutput | None = None
    new_events: tuple[SentinelEvent, ...] = ()
    catching_up: bool = False


@dataclass(frozen=True, slots=True)
class P4Outputs:
    """一轮 P4 的产出。

    Attributes:
        patched: 替换同名块（`PATCHED_BLOCKS` 的子集，且本轮确实要发布）。
        extra: 新增的块（`EXTRA_BLOCKS` 的子集）。
        cadences: `extra` 各块信封里的 `cadence_s`；`patched` 的块沿用原来的周期。
        failed: 本轮抛了异常的部分（任务名，或 "recorder" / "structure_feed" / "p4"）。
    """

    patched: Mapping[str, BaseModel] = field(default_factory=_nothing)
    extra: Mapping[str, BaseModel] = field(default_factory=_nothing)
    cadences: Mapping[str, int] = field(default_factory=_nothing)
    failed: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class JobResult:
    """一个任务一次运行的产出；字段含义同 `P4Outputs`。

    `patched` 的类型必须与原块一致；本轮不发布的块（不在 `ctx.blocks` 里）的补丁会被直接忽略，
    不算错。`extra` 的类型必须与契约注册表一致。两者都会按契约重新校验一遍
    （`model_copy(update=…)` 不校验，拼错了在这里就会被发现）。`cadences` 只对 `extra` 有效，
    不给时用注册表里的默认周期。有一项不合规，整个任务这一轮的产出都作废并记为失败。
    """

    patched: Mapping[str, BaseModel] = field(default_factory=_nothing)
    extra: Mapping[str, BaseModel] = field(default_factory=_nothing)
    cadences: Mapping[str, int] = field(default_factory=_nothing)


NOTHING: Final = JobResult()
"""这一轮没有要发布的东西。"""


@dataclass(frozen=True, slots=True)
class P4Deps:
    """任务能用到的全部依赖。

    Attributes:
        store: P4 的表。
        reader: 本轮的序列读取器（每轮一份快照，读过的 K 线不重复读库）。
        rules_dir: `MARKET_P4_RULES_DIR`；None 用各包内的默认规则文件。
        settings: 环境配置。
        market: 行情库的只读用途（P2 事件表、单根 1m 条等 `reader` 没有的东西）。
    """

    store: P4Store
    reader: SeriesReader
    rules_dir: Path | None
    settings: Settings
    market: Store


@runtime_checkable
class P4Job(Protocol):
    """一个 P4 任务。"""

    name: str

    def due(self, now_ms: int) -> bool:
        """这一轮要不要跑。必须很快、不读库；异常按任务失败处理。"""
        ...

    def run(self, ctx: CycleCtx, deps: P4Deps) -> JobResult:
        """跑一次。同步；可以抛异常。"""
        ...


@runtime_checkable
class P4Source(Protocol):
    """一个 P4 采集源（多空比、纳指代理、链上、日程源各一个）。

    调度由运行时统一管：成功后隔 `interval_s` 再拉，失败后隔较短的重试间隔；
    同一个源不会并发调用；彼此隔离，任何一个抛异常只影响自己。
    """

    name: str
    interval_s: int

    async def collect(self, now_ms: int) -> int:
        """拉一次并落库，返回新写入的行数。失败抛异常（由运行时记日志并安排重试）。"""
        ...

    def health(self) -> tuple[SourceHealth, ...]:
        """健康状态，进 `market.data_health`。"""
        ...

    async def aclose(self) -> None:
        """释放连接，可重复调用。"""
        ...


@dataclass(frozen=True, slots=True)
class SourceDeps:
    """建采集源要用的依赖（见 `market.p4.macro.build.build_sources`）。

    Attributes:
        store: P4 的表（写 `p4_metric_points`）。
        market: 行情库（QQQ 的 K 线经 `upsert_bars_htf` 写进 `bars_htf`，`symbol="QQQ"`）。
        binance: 运行时现有的币安采集器，取高周期 K 线用；没有装配时为 None。不归采集源关闭。
    """

    settings: Settings
    clock: Clock
    store: P4Store
    market: Store
    binance: KlinesHtfSource | None
