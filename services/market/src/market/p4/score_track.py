"""线上与影子两版的并行对照（P6 规格 1.8 / 3.2）：换版条件里「并行满 60 天」走到了哪一步。

- **只比共同的正式格**：两版（同一配置哈希）都在线上算过的格。电脑合着盖子错过的格、影子停掉的那几天
  都不算，所以天数按「共同格数 ÷ 每天 6 格」折算，不看首末两格隔了多久。
- 收益取这一格之后 24 小时，与哨兵事后表现同一个来源、同一套口径；分档偏多看涨、偏空看跌，中性不算。
- 相邻两格的 24 小时窗口重叠着，几十格并不等于几十个独立样本，页面要写明。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from itertools import pairwise
from pathlib import Path
from statistics import fmean
from typing import Final

from common.logging import get_logger
from contract import SAMPLE_MIN_N, ShadowTrack, VersionTrack
from market.p4.outcomes_baseline import BaselineLabels, window_bars
from market.p4.storage import P4Store, ScoreRecord
from quant.asof import AsOf
from quant.outcomes import DEFAULT_OUTCOMES_FILE, OutcomeRules, load_outcome_rules
from quant.series import DAY_MS, OFFICIAL_STEP_MS, SeriesReader

__all__ = ["DAYS_NEED", "KV_PREFIX", "ScoreTrack", "build_track", "shadow_track"]

_log = get_logger(__name__)
DAYS_NEED: Final = 60
"""换版要求的并行天数（P4 规格 5.4）。"""
KV_PREFIX: Final = "score.track"
_WINDOW_H: Final = 24
_SLOTS_PER_DAY: Final = DAY_MS // OFFICIAL_STEP_MS
_PCT: Final = 100
_DIGITS: Final = 4
_SIDE: Final[Mapping[str, int]] = {"strong_bull": 1, "bull": 1, "bear": -1, "strong_bear": -1}
"""分档 → 看哪个方向；中性不在里面。"""


def _version(rows: Sequence[ScoreRecord], returns: Mapping[int, float]) -> VersionTrack:
    """一版在共同格上的累计；`rows` 按时刻升序、至少一行。"""
    bands = [row.band for row in rows if row.band is not None]
    aligned = [
        _SIDE[row.band] * returns[row.ts_ms]
        for row in rows
        if row.band is not None and row.band in _SIDE and row.ts_ms in returns
    ]
    enough = len(aligned) >= SAMPLE_MIN_N
    return VersionTrack(
        scorer_version=rows[0].scorer_version, slots=len(rows),
        null_slots=sum(row.score is None for row in rows),
        avg_coverage=round(min(1.0, fmean(row.coverage for row in rows)), _DIGITS),
        band_changes=sum(before != after for before, after in pairwise(bands)),
        filled_24h=len(aligned),
        aligned_ret_24h_pct=round(fmean(aligned), _DIGITS) if enough else None,
    )  # fmt: skip


def _agree_pct(live: Sequence[ScoreRecord], shadow: Sequence[ScoreRecord]) -> float | None:
    """两版都有分档的格里，档位相同的占比；一格都没有为 None。"""
    pairs = [
        (a.band, b.band) for a, b in zip(live, shadow, strict=True)
        if a.band is not None and b.band is not None
    ]  # fmt: skip
    return round(_PCT * sum(a == b for a, b in pairs) / len(pairs), 1) if pairs else None


def shadow_track(
    live: Sequence[ScoreRecord], shadow: Sequence[ScoreRecord], returns: Mapping[int, float]
) -> ShadowTrack | None:
    """两版的线上记录 → 对照；没有共同的格返回 None。

    Args:
        live / shadow: 各自一个（版本, 配置哈希）的全部线上记录，按时刻升序。
        returns: 正式格 → 之后 24 小时的收益，%；还没走完窗口的格不在里面。
    """
    shared = {row.ts_ms for row in live} & {row.ts_ms for row in shadow}
    if not shared:
        return None
    ours = [row for row in live if row.ts_ms in shared]
    theirs = [row for row in shadow if row.ts_ms in shared]
    return ShadowTrack(
        since_ms=min(shared), days=len(shared) // _SLOTS_PER_DAY, days_need=DAYS_NEED,
        agree_pct=_agree_pct(ours, theirs),
        rows=(_version(ours, returns), _version(theirs, returns)),
    )  # fmt: skip


class ScoreTrack:
    """取 24 小时收益并拼对照。只在计算线程里用，不加锁。"""

    def __init__(self, store: P4Store, rules: OutcomeRules) -> None:
        self._rules = rules.model_copy(update={"windows_h": (_WINDOW_H,)})
        self._labels = BaselineLabels(store, self._rules, prefix=KV_PREFIX)

    def build(
        self, live: Sequence[ScoreRecord], shadow: Sequence[ScoreRecord], reader: SeriesReader,
        now_ms: int,
    ) -> ShadowTrack | None:  # fmt: skip
        """
        Args:
            reader: 行情读取器；只看得到 `now_ms` 为止的数据。
        """
        if not live or not shadow:
            return None
        start_ms = max(live[0].ts_ms, shadow[0].ts_ms)
        read = window_bars(AsOf(reader, now_ms, strict=True), self._rules)
        # 缺 K 线的格从不作废（settled=False）：电脑睡了几天醒来，这一轮多半跑在回补之前，
        # 作废了就要等到重启才会再算。每小时只多试几格，不值得为它判断回补做没做完。
        labels = self._labels.refresh(read, start_ms, now_ms, settled=False)[_WINDOW_H]
        return shadow_track(live, shadow, {label.t_ms: label.ret_pct for label in labels})


def build_track(store: P4Store, rules_dir: Path | None) -> ScoreTrack | None:
    """启动时调用一次；收益口径的规则读不到时返回 None：只少对照那一节，两版评分照出。"""
    try:
        path = None if rules_dir is None else rules_dir / DEFAULT_OUTCOMES_FILE
        return ScoreTrack(store, load_outcome_rules(path))
    except Exception as exc:
        _log.exception("score_track_disabled", error=type(exc).__name__)
        return None
