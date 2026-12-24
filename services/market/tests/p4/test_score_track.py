"""影子对照：只比共同的格、天数按实际并行折算、收益顺着分档看、样本不够不给均值。"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import pytest

from contract import SAMPLE_MIN_N
from market.p4.outcomes_baseline import KV_PREFIX as OUTCOMES_PREFIX
from market.p4.reader import MarketReader
from market.p4.score_track import DAYS_NEED, KV_PREFIX, build_track, shadow_track
from market.p4.storage import P4Store, ScoreRecord
from market.storage.repo import MarketRepo
from quant.outcomes import DEFAULT_OUTCOMES_FILE, load_outcome_rules
from quant.scorer.model import BandCode
from quant.scorer.score import band_of
from quant.series import OFFICIAL_STEP_MS

from .helpers import DAY, HOUR, MIN, SYMBOL, T0, bars
from .scorer_rig import LIVE, PARAMS, logged


def rows(
    scores: Sequence[int | None], *, version: str = "a", start_ms: int = T0, coverage: float = 0.9
) -> list[ScoreRecord]:
    """从 `start_ms` 起每个正式格一行。"""

    def band(score: int | None) -> BandCode | None:
        return None if score is None else band_of(score, LIVE.rules.bands).code

    return [
        ScoreRecord(
            ts_ms=start_ms + i * OFFICIAL_STEP_MS, scorer_version=version, config_hash="h",
            source="live", role="live", official=True, score=score, band=band(score),
            coverage=coverage, core_coverage=1.0, contributions=(), created_ms=0,
        )
        for i, score in enumerate(scores)
    ]  # fmt: skip


def test_no_shared_slot_means_no_track() -> None:
    assert shadow_track([], [], {}) is None
    assert shadow_track(rows([1]), [], {}) is None
    assert shadow_track(rows([1]), rows([1], start_ms=T0 + OFFICIAL_STEP_MS), {}) is None


def test_only_shared_slots_count_and_days_follow_them() -> None:
    """影子晚来 3 格、中间停过 6 格：首末隔着两天多，实际并行只有 10 格 = 1 天。"""
    live = rows([20] * 19)
    shadow = [r for i, r in enumerate(rows([20] * 19, version="b")) if i >= 3 and not 6 <= i < 12]
    found = shadow_track(live, shadow, {})
    assert found is not None
    assert (found.since_ms, found.days, found.days_need) == (
        T0 + 3 * OFFICIAL_STEP_MS, 1, DAYS_NEED,
    )  # fmt: skip
    assert [row.slots for row in found.rows] == [10, 10]
    assert [row.scorer_version for row in found.rows] == ["a", "b"]


@pytest.mark.parametrize(("slots", "days"), [(1, 0), (5, 0), (6, 1), (11, 1), (360, 60)])
def test_a_day_is_six_slots(slots: int, days: int) -> None:
    found = shadow_track(rows([1] * slots), rows([1] * slots, version="b"), {})
    assert found is not None
    assert found.days == days


def test_agreement_only_compares_slots_where_both_have_a_band() -> None:
    found = shadow_track(rows([20, 20, None, -20]), rows([30, -20, 20, None], version="b"), {})
    assert found is not None
    assert found.agree_pct == 50.0
    assert [row.null_slots for row in found.rows] == [1, 1]
    nothing = shadow_track(rows([None]), rows([None], version="b"), {})
    assert nothing is not None
    assert nothing.agree_pct is None


def test_band_changes_skip_the_slots_without_a_score() -> None:
    found = shadow_track(rows([20, None, 30, -20, 0]), rows([0] * 5, version="b"), {})
    assert found is not None
    assert [row.band_changes for row in found.rows] == [2, 0]


def test_returns_follow_the_band_and_neutral_does_not_count() -> None:
    n = SAMPLE_MIN_N
    live, shadow = rows([20] * n), rows([-60] * (n - 1) + [0], version="b")
    returns = {row.ts_ms: 1.5 for row in live}
    found = shadow_track(live, shadow, returns)
    assert found is not None
    ours, theirs = found.rows
    assert (ours.filled_24h, ours.aligned_ret_24h_pct) == (n, 1.5)
    assert (theirs.filled_24h, theirs.aligned_ret_24h_pct) == (n - 1, None)  # 差一格就不给
    flipped = shadow_track(shadow, live, returns)
    assert flipped is not None
    full = shadow_track(rows([-60] * n), shadow, returns)
    assert full is not None
    assert full.rows[0].aligned_ret_24h_pct == -1.5


def test_slots_whose_window_is_not_over_are_not_filled() -> None:
    live = rows([20] * 8)
    found = shadow_track(live, rows([20] * 8, version="b"), {live[0].ts_ms: 1.0})
    assert found is not None
    assert [row.filled_24h for row in found.rows] == [1, 1]


# ---------------------------------------------------------------- 接上行情
def reader(repo: MarketRepo, store: P4Store, now_ms: int) -> MarketReader:
    return MarketReader(repo, store, SYMBOL, now_ms, PARAMS)


def test_returns_come_from_stored_bars_and_survive_a_restart(
    repo: MarketRepo, store: P4Store
) -> None:
    repo.upsert_bars_1m(bars(T0, 3 * 24 * 60, 100_000.0))  # 每分钟 +1
    live, shadow = rows([20] * 18), rows([-20] * 18, version="b")
    track = build_track(store, None)
    assert track is not None
    settle = load_outcome_rules().settle_delay_min * MIN
    due = T0 + DAY + settle
    early = track.build(live, shadow, reader(repo, store, due - 1), due - 1)
    assert early is not None
    assert early.rows[0].filled_24h == 0
    now = T0 + 2 * DAY + settle
    found = track.build(live, shadow, reader(repo, store, now), now)
    assert found is not None
    assert [row.filled_24h for row in found.rows] == [7, 7]  # T0 … T0 + 24h 共 7 格走完了窗口
    assert store.kv_get(f"{KV_PREFIX}:outcomes-v1:24h:2026-12") is not None
    assert store.kv_get(f"{OUTCOMES_PREFIX}:outcomes-v1:24h:2026-12") is None  # 不碰体检任务的缓存
    fresh = build_track(store, None)
    assert fresh is not None
    blind = MarketReader(repo, store, "ETH", now, PARAMS)  # 没有 K 线可读，只剩落库的标签
    assert fresh.build(live, shadow, blind, now) == found


def test_bars_backfilled_days_later_still_fill_the_slots(repo: MarketRepo, store: P4Store) -> None:
    """睡了几天醒来：第一轮评分跑在回补之前，缺 K 线的格不能就此作废，回补完下一轮要补上。"""
    live, shadow = rows([20] * 6), rows([-20] * 6, version="b")
    track = build_track(store, None)
    assert track is not None
    now = T0 + 10 * DAY
    asleep = track.build(live, shadow, reader(repo, store, now), now)
    assert asleep is not None
    assert [row.filled_24h for row in asleep.rows] == [0, 0]
    repo.upsert_bars_1m(bars(T0, 3 * 24 * 60))
    awake = track.build(live, shadow, reader(repo, store, now + HOUR), now + HOUR)
    assert awake is not None
    assert [row.filled_24h for row in awake.rows] == [6, 6]


def test_nothing_is_built_before_both_versions_have_scored(
    repo: MarketRepo, store: P4Store
) -> None:
    track = build_track(store, None)
    assert track is not None
    view = reader(repo, store, T0 + HOUR)
    assert track.build(rows([1]), [], view, T0 + HOUR) is None
    assert track.build([], rows([1]), view, T0 + HOUR) is None


def test_unreadable_return_rules_only_lose_the_track(
    store: P4Store, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    (tmp_path / DEFAULT_OUTCOMES_FILE).write_text("{}", encoding="utf-8")
    with caplog.at_level("ERROR", logger="market.p4.score_track"):
        assert build_track(store, tmp_path) is None
    assert logged(caplog, "score_track_disabled")["error"] == "RulesError"
