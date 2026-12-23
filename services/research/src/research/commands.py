"""各子命令的参数类型与运行上下文：命令行负责解析，各模块只看这里的类型。

处理函数的统一签名是 `(ctx: CommandContext, args: <对应的 Args>) -> int`，返回进程退出码：
0 成功、1 可以预期的失败。可以预期的失败也可以直接抛 `ResearchError`。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from common.clock import Clock
from research.config import Settings

__all__ = [
    "BackfillArgs",
    "CommandContext",
    "EvalScorerArgs",
    "ExportBarsArgs",
    "ExportPanelArgs",
    "FitScorerArgs",
    "ImportP2Args",
    "ImportPanelArgs",
    "PanelBuildArgs",
    "PivotsInitArgs",
    "StatusArgs",
    "StudyEventsArgs",
    "StudyFactorsArgs",
]


@dataclass(frozen=True, slots=True)
class CommandContext:
    """处理函数拿到的运行上下文。

    Attributes:
        settings: 环境变量配置。
        clock: 时钟；处理函数不许自己读系统时间（测试要能注入）。
    """

    settings: Settings
    clock: Clock


@dataclass(frozen=True, slots=True)
class BackfillArgs:
    """`backfill`：回补长历史，断点续传，可重复执行。

    Attributes:
        source: 来源名，或 "all"。
        from_ms / to_ms: 回补区间；`to_ms=None` 表示到当前时刻。
    """

    source: str
    from_ms: int
    to_ms: int | None


@dataclass(frozen=True, slots=True)
class StatusArgs:
    """`status`：各序列的覆盖范围与缺口，没有参数。"""


@dataclass(frozen=True, slots=True)
class ExportBarsArgs:
    """`export bars`：把 K 线与点序列导出成交换目录。

    Attributes:
        from_ms / to_ms: 按可得时刻的区间 (from_ms, to_ms]。
        out: 输出目录；已存在且非空时拒绝写入。
    """

    from_ms: int
    to_ms: int
    out: Path


@dataclass(frozen=True, slots=True)
class ExportPanelArgs:
    """`export panel`：导出一份面板。

    Attributes:
        panel_id: 面板标识。
        seedable: True 只导出 `seedable=true` 的因子，且只要正式格（回灌线上基线用）。
        out: 输出文件（JSON Lines）。
    """

    panel_id: str
    seedable: bool
    out: Path


@dataclass(frozen=True, slots=True)
class ImportP2Args:
    """`import p2`：导入长回放产物（events / p2_metrics / pivots / summary）。"""

    directory: Path


@dataclass(frozen=True, slots=True)
class ImportPanelArgs:
    """`import market-panel`：导入线上面板导出文件（C 级因子只有这一个来源）。"""

    file: Path


@dataclass(frozen=True, slots=True)
class PanelBuildArgs:
    """`panel build`：在正式格上重算全部有长历史的因子。

    Attributes:
        from_ms / to_ms: 正式格区间，两端都含。
        panel_id: 指定面板标识；None 时由因子集版本与 `data_hash` 生成。同名面板只续算缺的格。
    """

    from_ms: int
    to_ms: int
    panel_id: str | None


@dataclass(frozen=True, slots=True)
class StudyFactorsArgs:
    """`study factors`：因子研究。

    Attributes:
        panel_id: 面板标识。
        windows_h: 标签窗口，小时，升序。
        unseal_holdout: True 才允许读封存留出集；每次开封记入 `r_runs`。
    """

    panel_id: str
    windows_h: tuple[int, ...]
    unseal_holdout: bool


@dataclass(frozen=True, slots=True)
class StudyEventsArgs:
    """`study events`：事件研究。

    Attributes:
        events_file: 线上导出的事件文件；None 时用库里长回放导入的 `r_events`。
        windows_h: 统计窗口，小时，升序。
        split_factor: 按事件时刻该因子的三分位切分；None 不切。需要同时给 `panel_id`。
        panel_id: `split_factor` 的取值来自哪份面板。
        unseal_holdout: 同 `StudyFactorsArgs`。
    """

    events_file: Path | None
    windows_h: tuple[int, ...]
    split_factor: str | None
    panel_id: str | None
    unseal_holdout: bool


@dataclass(frozen=True, slots=True)
class FitScorerArgs:
    """`fit scorer`：定权，产出新的规则文件与报告。只用非留出部分，没有开封参数。

    Attributes:
        panel_id: 面板标识。
        scorer_version: 新规则文件的版本名，如 "scorer_v1_0"；已存在时拒绝覆盖。
    """

    panel_id: str
    scorer_version: str


@dataclass(frozen=True, slots=True)
class EvalScorerArgs:
    """`eval scorer`：在一份面板上评估规则文件（IC、分档单调性、换手）。

    Attributes:
        panel_id: 面板标识。
        scorer_file: 被评估的规则文件。
        baseline_file: 对照的规则文件；None 不对照。
        unseal_holdout: 同 `StudyFactorsArgs`；只有开封的评估才能把留出集结果写进 `provenance`。
    """

    panel_id: str
    scorer_file: Path
    baseline_file: Path | None
    unseal_holdout: bool


@dataclass(frozen=True, slots=True)
class PivotsInitArgs:
    """`pivots init`：用长回放的拐点与长历史条件算出初始组合库（属于样本内结果）。

    Attributes:
        panel_id: 长历史面板，X6 / X8 / X9 / X11 从里面取值；也定下开发区与留出集的边界。
        out: 输出文件（JSON Lines，每行一个组合统计）。
    """

    panel_id: str
    out: Path
