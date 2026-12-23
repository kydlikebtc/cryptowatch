"""来源状态与日历结果的落库：重启后还在，坏数据当作没有。"""

from __future__ import annotations

import pytest

from market.p4.macro.calendar import CalendarEntry, CalendarFeed
from market.p4.macro.state import MacroState, SourceStatus
from market.p4.storage import P4Store

NOW = 1_798_016_600_000
FEED = CalendarFeed(
    source="fed",
    kinds=frozenset({"fomc"}),
    entries=(
        CalendarEntry("fomc", NOW - 1),
        CalendarEntry("fomc", NOW + 1, tentative=True, title="议息会议"),
    ),
    fetched_ms=NOW,
)


def test_status_round_trip(store: P4Store) -> None:
    state = MacroState(store)
    assert state.status("qqq") is None
    state.record("qqq", SourceStatus(False, NOW, "HTTP 503"))
    assert MacroState(store).status("qqq") == SourceStatus(False, NOW, "HTTP 503")
    assert state.status("bitview") is None


def test_feed_survives_a_restart_without_past_entries(store: P4Store) -> None:
    MacroState(store).save_feed(FEED, NOW)
    kept = MacroState(store).feed("fed")
    assert kept is not None
    assert (kept.source, kept.kinds, kept.fetched_ms) == ("fed", FEED.kinds, NOW)
    assert kept.entries == FEED.entries[1:]


@pytest.mark.parametrize("raw", ["不是 JSON", "{}", '{"source":"bea"}', "[]"])
def test_broken_rows_count_as_missing(
    store: P4Store, raw: str, caplog: pytest.LogCaptureFixture
) -> None:
    store.kv_set("macro.calendar.fed", raw, NOW)
    store.kv_set("macro.status.fed", raw, NOW)
    state = MacroState(store)
    assert (state.feed("fed"), state.status("fed")) == (None, None)
    assert "macro_state_unreadable" in caplog.messages


def test_a_feed_stored_under_the_wrong_name_is_ignored(store: P4Store) -> None:
    state = MacroState(store)
    state.save_feed(FEED, NOW)
    store.kv_set("macro.calendar.bea", store.kv_get("macro.calendar.fed") or "", NOW)
    assert state.feed("bea") is None
