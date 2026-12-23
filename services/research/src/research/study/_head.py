"""研究类报告的首页：因子研究、事件研究与定权用同一种算法得出样本数与行情说明。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from quant.stats.effn import overlap_n_eff
from research.storage.engine import ResearchStore
from research.storage.runs import RunRecord
from research.study._labels import market_note
from research.study._rules import study_rules
from research.study.report import ReportHead

__all__ = ["study_head"]


def study_head(
    store: ResearchStore,
    run: RunRecord,
    *,
    span_ms: tuple[int, int],
    n_bars: int,
    windows_h: Sequence[int],
    above: Mapping[int, bool],
    n_hypotheses: int,
) -> ReportHead:
    """组装首页。有效样本数按最长的窗口折算，取最保守的一个。

    Args:
        span_ms: 实际用到的样本区间；没开封就到开发区为止。
        n_bars: 实际用到的正式格数。
        above: 这些格的行情状态，见 `research.study._labels.above_moving_average`。
    """
    return ReportHead(
        n_hypotheses=n_hypotheses,
        holdout_opens=store.runs.holdout_opens(run.data_hash),
        holdout_opens_all=store.runs.holdout_opens(),
        data_hash=run.data_hash,
        code_rev=run.code_rev,
        span_ms=span_ms,
        n_bars=n_bars,
        n_eff=int(overlap_n_eff(n_bars, max(windows_h))),
        market_note=market_note(*span_ms, above, study_rules()),
    )
