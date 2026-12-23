"""研究报告的公共骨架（P4 规格 4.7）：报告首页、运行的登记与完成。

顺序固定：`start_run` 登记 → 读数据、计算 → `finish_run` 落盘并补上完成信息。
读留出集之前必须先登记；中途失败的运行也留着登记，照样计入「留出集已查看」。
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Final

from common.logging import get_logger
from quant.rules import canonical_json
from research.commands import CommandContext
from research.errors import ResearchError
from research.storage.engine import ResearchStore
from research.storage.runs import RunKind, RunRecord
from research.study._registry import code_rev, make_run_dir, run_id_of, write_report

__all__ = ["ReportHead", "finish_run", "head_lines", "start_run"]

_log = get_logger(__name__)
_SIGNIFICANCE: Final = 0.05
_RESERVED: Final = ("head", "run")


@dataclass(frozen=True, slots=True)
class ReportHead:
    """报告首页必须写的内容。

    Attributes:
        n_hypotheses: 本次检验的假设个数 K。
        holdout_opens: 这份数据的留出集已被查看的次数（含本次）。
        holdout_opens_all: 全部数据版本合计的次数。面板一延长数据版本就变，只看前者会从 0 重数。
        data_hash / code_rev: 数据与代码版本。
        span_ms: 样本区间（起，止）。
        n_bars / n_eff: 正式格数与有效样本数（按本次最长的标签窗口折算，取最保守的一个）。
        market_note: 行情覆盖不足以代表完整牛熊时的一句说明；足够为 None。
    """

    n_hypotheses: int
    holdout_opens: int
    holdout_opens_all: int
    data_hash: str
    code_rev: str
    span_ms: tuple[int, int]
    n_bars: int
    n_eff: int
    market_note: str | None


def _day(ts_ms: int) -> str:
    return f"{dt.datetime.fromtimestamp(ts_ms / 1000, dt.UTC):%Y-%m-%d %H:%M}"


def head_lines(head: ReportHead) -> tuple[str, ...]:
    """报告开头的固定句子。首行恒为：

    「本次检验了 K 个假设，按 5% 显著性预期约 0.05K 个假阳性。」；次行
    「留出集已查看：本份数据 N 次 / 全部数据 M 次。」；其后是样本区间与样本数、数据与代码版本，
    最后是行情说明（有才写）。
    """
    k = head.n_hypotheses
    expected = f"{round(k * _SIGNIFICANCE, 2):g}"
    start, end = (_day(ts) for ts in head.span_ms)
    lines = (
        f"本次检验了 {k} 个假设，按 5% 显著性预期约 {expected} 个假阳性。",
        f"留出集已查看：本份数据 {head.holdout_opens} 次 / 全部数据 {head.holdout_opens_all} 次。",
        f"样本区间 {start} 至 {end}（UTC），共 {head.n_bars} 个正式格，有效样本数约 {head.n_eff}。",
        f"数据版本 {head.data_hash[:12]}，代码版本 {head.code_rev}。",
    )
    return lines if head.market_note is None else (*lines, head.market_note)


def start_run(
    ctx: CommandContext,
    store: ResearchStore,
    kind: RunKind,
    data_hash: str,
    params: Mapping[str, Any],
    *,
    unseal_holdout: bool,
) -> RunRecord:
    """登记一次运行并建好产物目录；读留出集之前必须先调用它。

    Raises:
        StorageError: 登记失败。
        ResearchError: 产物目录建不出来（登记已经写下，按未完成的运行保留）。
    """
    started_ms = ctx.clock.now_ms()
    run = RunRecord(
        run_id=run_id_of(kind, started_ms, data_hash),
        kind=kind,
        started_ms=started_ms,
        finished_ms=None,
        code_rev=code_rev(),
        data_hash=data_hash,
        params_json=canonical_json(params),
        n_hypotheses=0,
        holdout_unsealed=unseal_holdout,
        summary_json=None,
    )
    store.runs.start(run)
    if unseal_holdout:
        _log.warning("holdout_unsealed", run_id=run.run_id, kind=kind, data_hash=data_hash,
                     opens=store.runs.holdout_opens(data_hash))  # fmt: skip
    make_run_dir(ctx.settings.runs_dir, run.run_id)
    return run


def finish_run(
    ctx: CommandContext,
    store: ResearchStore,
    run: RunRecord,
    head: ReportHead,
    body: Mapping[str, Any],
) -> Path:
    """写 `runs/<run_id>/report.json`（规范 JSON，`head` 在最前）并补上完成信息，返回文件路径。

    Args:
        body: 报告正文，键不许叫 `head` / `run`；数值里不许有 NaN。

    Raises:
        ResearchError: 写盘或登记失败。
    """
    clash = [key for key in _RESERVED if key in body]
    if clash:
        raise ResearchError(f"报告正文不许用保留键: {clash}")
    summary = {"lines": list(head_lines(head)), **asdict(head)}
    about = {"run_id": run.run_id, "kind": run.kind, "started_ms": run.started_ms,
             "holdout_unsealed": run.holdout_unsealed, "params_json": run.params_json}  # fmt: skip
    report = {"head": summary, "run": about, **body}
    path = write_report(ctx.settings.runs_dir / run.run_id, report)
    store.runs.finish(run.run_id, ctx.clock.now_ms(), head.n_hypotheses, canonical_json(summary))
    for line in head_lines(head):
        _log.info("report_head", run_id=run.run_id, line=line)
    _log.info("report_written", run_id=run.run_id, path=str(path))
    return path
