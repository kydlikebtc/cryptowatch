"""数据源健康统计。"""

from __future__ import annotations

from squeeze.collectors.health import HealthTracker
from squeeze.domain import SourceHealth


def test_initial_state_is_not_ok() -> None:
    tracker = HealthTracker("binance.rest", fail_threshold=3)
    assert tracker.snapshot() == SourceHealth(source="binance.rest", ok=False, error="尚未发出请求")


def test_success_marks_ok_with_latency() -> None:
    tracker = HealthTracker("okx.rest", fail_threshold=3)
    tracker.record_ok(now_ms=1_000, latency_ms=42)
    assert tracker.snapshot() == SourceHealth(
        source="okx.rest", ok=True, last_ok_ms=1_000, latency_ms=42, error=None
    )


def test_failures_below_threshold_keep_ok() -> None:
    tracker = HealthTracker("okx.rest", fail_threshold=3)
    tracker.record_ok(now_ms=1_000, latency_ms=42)
    tracker.record_failure("ReadTimeout")
    tracker.record_failure("ReadTimeout")
    assert tracker.snapshot().ok is True


def test_consecutive_failures_reach_threshold() -> None:
    tracker = HealthTracker("okx.rest", fail_threshold=2)
    tracker.record_ok(now_ms=1_000, latency_ms=42)
    tracker.record_failure("HTTP 503")
    tracker.record_failure("HTTP 429")
    snap = tracker.snapshot()
    assert snap.ok is False
    assert snap.error == "HTTP 429"
    assert snap.last_ok_ms == 1_000
    assert snap.latency_ms == 42


def test_success_resets_failure_streak() -> None:
    tracker = HealthTracker("okx.rest", fail_threshold=2)
    tracker.record_failure("HTTP 503")
    tracker.record_ok(now_ms=2_000, latency_ms=10)
    tracker.record_failure("HTTP 503")
    snap = tracker.snapshot()
    assert snap.ok is True
    assert snap.error is None


def test_never_succeeded_is_not_ok_after_single_failure() -> None:
    tracker = HealthTracker("okx.rest", fail_threshold=5)
    tracker.record_failure("ConnectError")
    snap = tracker.snapshot()
    assert snap.ok is False
    assert snap.error == "ConnectError"
    assert snap.last_ok_ms is None


# ---------------------------------------------------------------- 分组与过期（C-01 / R-02）


def test_group_failures_are_not_reset_by_other_groups_success() -> None:
    """/futures/data 全挂而 klines 正常：别的分组成功不能把这个分组的失败计数清零。"""
    tracker = HealthTracker("binance.rest", fail_threshold=3)
    for _ in range(3):
        tracker.record_failure("HTTP 403: 请求被拒绝", group="data")
        tracker.record_ok(now_ms=1_000, latency_ms=5, group="fapi")
    snap = tracker.snapshot()
    assert snap.ok is False
    assert snap.error == "data: HTTP 403: 请求被拒绝"
    assert snap.last_ok_ms == 1_000


def test_group_success_resets_only_its_own_streak() -> None:
    tracker = HealthTracker("binance.rest", fail_threshold=2)
    tracker.record_failure("HTTP 503", group="data")
    tracker.record_ok(now_ms=1_000, latency_ms=5, group="data")
    tracker.record_failure("HTTP 503", group="data")
    assert tracker.snapshot().ok is True


def test_stale_last_ok_is_not_ok() -> None:
    """成功过一次但已经很久没有成功：即使没有记到失败也判为不可用。"""
    tracker = HealthTracker("binance.rest", fail_threshold=3, stale_after_ms=900_000)
    tracker.record_ok(now_ms=1_000, latency_ms=5)
    assert tracker.snapshot(now_ms=901_000).ok is True
    snap = tracker.snapshot(now_ms=901_001)
    assert snap.ok is False
    assert snap.error is not None
    assert "900" in snap.error
    assert snap.last_ok_ms == 1_000


def test_stale_prefers_last_error_as_reason() -> None:
    tracker = HealthTracker("binance.rest", fail_threshold=9, stale_after_ms=1_000)
    tracker.record_ok(now_ms=0, latency_ms=5)
    tracker.record_failure("HTTP 403: 请求被拒绝")
    assert tracker.snapshot(now_ms=5_000).error == "HTTP 403: 请求被拒绝"


def test_snapshot_without_now_skips_stale_check() -> None:
    tracker = HealthTracker("binance.rest", fail_threshold=3, stale_after_ms=1)
    tracker.record_ok(now_ms=0, latency_ms=5)
    assert tracker.snapshot().ok is True
