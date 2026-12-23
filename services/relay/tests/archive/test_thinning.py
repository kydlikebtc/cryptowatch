"""抽稀与保留：每档的保留密度、档位交界、幂等、过期删除。"""

from __future__ import annotations

from collections.abc import Iterator
from itertools import pairwise
from pathlib import Path

import pytest

from relay.archive.store import ArchiveStore, Merge
from relay.archive.thinning import RetentionPolicy, Thinner, plan_merges
from relay.testing import SettingsFactory

from .archive_sample import DAY_MS, HOUR_MS, MINUTE_MS, db_path, fill, make_block, record, rows

NOW = 1_800_000_000_000
MID_STEP = 300_000
POLICY = RetentionPolicy(
    full_ms=7 * DAY_MS,
    mid_ms=30 * DAY_MS,
    mid_step_ms=MID_STEP,
    coarse_step_ms=HOUR_MS,
    max_ms=365 * DAY_MS,
)


@pytest.fixture
def store(tmp_path: Path) -> Iterator[ArchiveStore]:
    opened = ArchiveStore(f"sqlite:///{db_path(tmp_path)}")
    yield opened
    opened.close()


def _run(store: ArchiveStore, now_ms: int = NOW, policy: RetentionPolicy = POLICY) -> int:
    return sum(Thinner(store, policy).steps(now_ms))


def test_plan_keeps_the_first_of_each_bucket() -> None:
    assert plan_merges((), 10) == ()
    assert plan_merges((3, 10, 25), 10) == ()
    assert plan_merges((3, 4, 9, 10, 19, 25), 10) == (Merge(3, (4, 9)), Merge(10, (19,)))


def test_policy_comes_from_settings(make_settings: SettingsFactory) -> None:
    assert RetentionPolicy.from_settings(make_settings()) == POLICY
    tiers = POLICY.tiers(NOW)
    assert [(t.start_ms, t.end_ms, t.step_ms) for t in tiers] == [
        (NOW - 365 * DAY_MS, NOW - 30 * DAY_MS, HOUR_MS),
        (NOW - 30 * DAY_MS, NOW - 7 * DAY_MS, MID_STEP),
    ]


def test_each_tier_keeps_the_configured_density(store: ArchiveStore, tmp_path: Path) -> None:
    recent = range(NOW - 2 * HOUR_MS, NOW, MINUTE_MS)
    mid = range(NOW - 10 * DAY_MS, NOW - 10 * DAY_MS + 3 * HOUR_MS, MINUTE_MS)
    coarse = range(NOW - 40 * DAY_MS, NOW - 40 * DAY_MS + 5 * HOUR_MS, MINUTE_MS)
    ancient = range(NOW - 366 * DAY_MS, NOW - 366 * DAY_MS + HOUR_MS, MINUTE_MS)
    for part in (recent, mid, coarse, ancient):
        fill(store, "market", part)

    removed = _run(store)

    kept = [t for t, _ in rows(db_path(tmp_path))]
    assert [t for t in kept if t in recent] == list(recent)  # 7 天内一份不少
    for part, step in ((mid, MID_STEP), (coarse, HOUR_MS)):
        found = [t for t in kept if part.start <= t < part.stop]
        buckets = {t // step for t in part}
        assert {t // step for t in found} == buckets  # 有数据的格都还有一份
        assert len(found) == len(buckets)  # 每格恰好一份
    assert not [t for t in kept if t < NOW - 365 * DAY_MS]
    assert removed == len(recent) + len(mid) + len(coarse) + len(ancient) - len(kept)


def test_thinning_is_idempotent_and_survives_tier_crossing(
    store: ArchiveStore, tmp_path: Path
) -> None:
    """每小时跑一次、窗口一路往前推，结果与最后一次性抽稀相同。"""
    span = range(NOW - 7 * DAY_MS - HOUR_MS, NOW - 7 * DAY_MS + HOUR_MS, MINUTE_MS)
    fill(store, "market", span)
    for hours in range(4):
        _run(store, NOW + hours * HOUR_MS + 7 * MINUTE_MS)
    assert _run(store, NOW + 4 * HOUR_MS) == 0
    kept = [t for t, _ in rows(db_path(tmp_path))]
    assert kept == sorted({min(t for t in span if t // MID_STEP == b) for b in _buckets(span)})
    _run(store, NOW + 30 * DAY_MS)
    hourly = [t for t, _ in rows(db_path(tmp_path))]
    assert len(hourly) == len({t // HOUR_MS for t in span})


def _buckets(times: range) -> set[int]:
    return {t // MID_STEP for t in times}


def test_the_last_seen_of_dropped_rows_survives_but_outages_stay_visible(
    store: ArchiveStore, tmp_path: Path
) -> None:
    base = (NOW - 10 * DAY_MS) // MID_STEP * MID_STEP
    alive = tuple(base + n * MINUTE_MS for n in range(5))
    after_outage = base + 4 * MID_STEP
    fill(store, "market", (*alive, after_outage))
    _run(store)
    assert rows(db_path(tmp_path)) == [
        (base, alive[-1]),
        (after_outage, after_outage),
    ]


def test_long_lived_content_is_not_expired(store: ArchiveStore, tmp_path: Path) -> None:
    born = NOW - 400 * DAY_MS
    record(store, make_block("macro", born, "same"))
    record(store, make_block("macro", NOW - DAY_MS, "same"))
    assert _run(store) == 0
    assert rows(db_path(tmp_path), "macro") == [(born, NOW - DAY_MS)]


def test_work_is_split_into_small_transactions(store: ArchiveStore) -> None:
    """一次抽稀分很多小步，写入线程可以在步与步之间先落新块。"""
    fill(store, "market", range(NOW - 10 * DAY_MS, NOW - 10 * DAY_MS + 5 * HOUR_MS, MINUTE_MS))
    fill(store, "range", range(NOW - 400 * DAY_MS, NOW - 400 * DAY_MS + HOUR_MS, MINUTE_MS))
    steps = list(Thinner(store, POLICY, batch=20).steps(NOW))
    assert len(steps) > 5
    assert all(0 < removed <= 24 for removed in steps)  # 一格最多多带 4 行
    assert sum(steps) == 300 - 60 + 60


def test_throttled_blocks_keep_their_spacing(store: ArchiveStore, tmp_path: Path) -> None:
    for t in range(NOW - 2 * HOUR_MS, NOW, MINUTE_MS):
        record(store, make_block("panorama", t, f"v{t}"), MID_STEP)
    _run(store)
    kept = [t for t, _ in rows(db_path(tmp_path), "panorama")]
    assert len(kept) == 24
    assert all(b - a >= MID_STEP for a, b in pairwise(kept))
