"""修订合并窗口（纯函数）：窗口内只重发一次、时钟回拨不卡死、快出保留期的立即放行。"""

from __future__ import annotations

from market.collectors.cex.revisions import NO_REVISIONS, Revision, note, take_due

T0 = 1_797_658_920_000
NOW = T0 + 62_000


def test_a_revision_waits_for_the_window_and_counts_what_it_merged() -> None:
    pending = note(note(NO_REVISIONS, T0, merged=1), T0, merged=2)
    pending, due = take_due(pending, NOW, window_ms=3_000, keep_from=T0)
    assert due == {}
    assert pending == {T0: Revision(merged=3, due_ms=NOW + 3_000)}

    pending = note(pending, T0, merged=1)  # 窗口内又来一笔：并入，不顺延
    pending, due = take_due(pending, NOW + 2_999, window_ms=3_000, keep_from=T0)
    assert due == {}
    pending, due = take_due(pending, NOW + 3_000, window_ms=3_000, keep_from=T0)
    assert pending == {}
    assert due == {T0: Revision(merged=4, due_ms=NOW + 3_000)}


def test_zero_window_releases_at_once() -> None:
    _, due = take_due(note(NO_REVISIONS, T0, merged=1), NOW, window_ms=0, keep_from=T0)
    assert list(due) == [T0]


def test_a_minute_about_to_leave_retention_is_released_early() -> None:
    pending = note(note(NO_REVISIONS, T0, merged=1), T0 + 60_000, merged=1)
    pending, due = take_due(pending, NOW, window_ms=3_000, keep_from=T0 + 60_000)
    assert list(due) == [T0]
    assert list(pending) == [T0 + 60_000]


def test_a_clock_stepping_back_does_not_strand_the_revision() -> None:
    pending, _ = take_due(note(NO_REVISIONS, T0, merged=1), NOW, window_ms=3_000, keep_from=T0)
    back = NOW - 3_600_000  # 对时把时钟往回拨了一小时
    pending, due = take_due(pending, back, window_ms=3_000, keep_from=T0)
    assert due == {}
    _, due = take_due(pending, back + 3_000, window_ms=3_000, keep_from=T0)
    assert list(due) == [T0]


def test_due_minutes_come_out_in_time_order() -> None:
    pending = note(note(NO_REVISIONS, T0 + 60_000, merged=1), T0, merged=1)
    _, due = take_due(pending, NOW, window_ms=0, keep_from=T0)
    assert list(due) == [T0, T0 + 60_000]
