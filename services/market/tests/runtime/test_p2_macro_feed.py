"""宏观输入的取数：公布满 15 分钟才读行情、读哪几段、缺条时等着、没有数据时只说一次。"""

from __future__ import annotations

import logging
from typing import Any

import pytest

from market.rules.macro_sentinels import load_macro_sentinel_rules
from market.rules.structure_model import StructureRules
from market.runtime.p2.macro_feed import MacroFeed
from market.sentinel.types import EngineCfg
from market.storage import StorageError
from market.storage.repo import MarketRepo

from ..sentinel.macro_factories import macro_event
from .p2_fakes import DAY, HOUR, MIN, T0, bar_1m

RELEASE = T0 + 3 * DAY + 13 * HOUR + 30 * MIN
NFP = macro_event("nfp", RELEASE)
MODULE = "market.runtime.p2.macro_feed"


@pytest.fixture
def macro(sentinel_cfg: EngineCfg) -> EngineCfg:
    return load_macro_sentinel_rules(sentinel_cfg)


@pytest.fixture
def feed(repo: MarketRepo, structure_rules: StructureRules, macro: EngineCfg) -> MacroFeed:
    return MacroFeed(repo, structure_rules, "BTC", macro)


def seed(repo: MarketRepo, start_ms: int, count: int, *, skip: tuple[int, ...] = ()) -> None:
    first = (start_ms - T0) // MIN
    rows = [
        bar_1m(venue, "perp", first + i)
        for venue in ("binance", "bybit")
        for i in range(count)
        if i not in skip
    ]
    repo.upsert_bars_1m(rows)


def named(caplog: pytest.LogCaptureFixture, event: str) -> list[dict[str, Any]]:
    return [r.ctx for r in caplog.records if r.getMessage() == event]  # type: ignore[attr-defined]


def test_no_calendar_is_silent_and_said_once(
    feed: MacroFeed, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO, logger=MODULE):
        for minute in range(5):
            assert feed.facts(None, T0 + minute * MIN) is None
        assert len(named(caplog, "macro_sentinels_idle")) == 1
        assert feed.facts((NFP,), T0 + 5 * MIN) is not None  # 日历来了：也说一次
        assert feed.facts((NFP,), T0 + 6 * MIN) is not None
        assert len(named(caplog, "macro_sentinels_ready")) == 1
        assert feed.facts(None, T0 + 7 * MIN) is None  # 又没了：是新情况，再说一次
    assert len(named(caplog, "macro_sentinels_idle")) == 2


def test_without_a_macro_rule_file_nothing_is_read(
    repo: MarketRepo, structure_rules: StructureRules, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO, logger=MODULE):
        assert MacroFeed(repo, structure_rules, "BTC", None).facts((NFP,), RELEASE) is None
    assert caplog.records == []


@pytest.mark.parametrize(
    ("age_ms", "read"),
    [(-MIN, False), (15 * MIN - 1, False), (15 * MIN, True), (60 * MIN, True),
     (60 * MIN + 1, False)],
)  # fmt: skip
def test_bars_are_read_only_while_a_summary_is_due(
    repo: MarketRepo, feed: MacroFeed, age_ms: int, read: bool
) -> None:
    seed(repo, RELEASE, 90)
    facts = feed.facts((NFP,), RELEASE + age_ms)
    assert facts is not None
    assert facts.events == (NFP,)
    assert bool(facts.releases) is read


def test_the_window_is_the_primary_series_right_after_the_release(
    repo: MarketRepo, feed: MacroFeed
) -> None:
    seed(repo, RELEASE - 30 * MIN, 120)
    for day in (1, 2, 3):
        seed(repo, RELEASE - day * DAY - 5 * MIN, 30)
    facts = feed.facts((NFP,), RELEASE + 20 * MIN)
    assert facts is not None
    bars = facts.bars_of(RELEASE)
    assert bars is not None
    assert [bar.open_ms for bar in bars.after] == [RELEASE + i * MIN for i in range(15)]
    assert {(bar.venue, bar.market) for bar in bars.after} == {("binance", "perp")}
    assert [day[0].open_ms for day in bars.base if day] == [
        RELEASE - day * DAY for day in (1, 2, 3)
    ]
    assert [len(day) for day in bars.base[:4]] == [15, 15, 15, 0]
    assert len(bars.base) == 30


def test_a_release_time_with_stray_seconds_starts_at_its_whole_minute(
    repo: MarketRepo, feed: MacroFeed
) -> None:
    seed(repo, RELEASE, 90)
    facts = feed.facts((macro_event("nfp", RELEASE + 1_000),), RELEASE + 15 * MIN)
    assert facts is not None
    assert facts.releases[0].ts_ms == facts.releases[0].after[0].open_ms == RELEASE


@pytest.mark.parametrize(("now_ms", "closed"), [(RELEASE + 10 * MIN - 1, 9),
                                                (RELEASE + 10 * MIN, 10)])  # fmt: skip
def test_a_minute_still_open_is_never_included(
    repo: MarketRepo, feed: MacroFeed, now_ms: int, closed: int
) -> None:
    """库里哪怕已经有没收盘的那根，也不许读出来。"""
    seed(repo, RELEASE, 90)
    assert len(feed._bars(RELEASE, 15, now_ms)) == closed


def test_missing_bars_are_waited_for_and_given_up_once(
    repo: MarketRepo, feed: MacroFeed, caplog: pytest.LogCaptureFixture
) -> None:
    seed(repo, RELEASE, 15, skip=(6, 7))
    with caplog.at_level(logging.INFO, logger=MODULE):
        for minute in range(15, 70):
            feed.facts((NFP,), RELEASE + minute * MIN)
    (waiting,) = named(caplog, "macro_reaction_waiting")
    assert (waiting["have"], waiting["want"], waiting["release_ms"]) == (13, 15, RELEASE)
    (skipped,) = named(caplog, "macro_reaction_skipped")
    assert skipped["reason"] == "bars_missing"


def test_bars_that_arrive_late_end_the_waiting(
    repo: MarketRepo, feed: MacroFeed, caplog: pytest.LogCaptureFixture
) -> None:
    seed(repo, RELEASE, 14)
    with caplog.at_level(logging.INFO, logger=MODULE):
        feed.facts((NFP,), RELEASE + 15 * MIN)
        seed(repo, RELEASE, 15)
        for minute in range(16, 70):
            feed.facts((NFP,), RELEASE + minute * MIN)
    assert len(named(caplog, "macro_reaction_waiting")) == 1
    assert len(named(caplog, "macro_reaction_bars_ready")) == 1
    assert named(caplog, "macro_reaction_skipped") == []


def test_starting_more_than_an_hour_late_says_why_nothing_comes(
    feed: MacroFeed, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO, logger=MODULE):
        for minute in range(3):
            facts = feed.facts((NFP,), RELEASE + (61 + minute) * MIN)
            assert facts is not None
            assert facts.releases == ()
    (skipped,) = named(caplog, "macro_reaction_skipped")
    assert skipped["reason"] == "too_late"


def test_medium_importance_alone_reads_no_bars(repo: MarketRepo, feed: MacroFeed) -> None:
    seed(repo, RELEASE, 90)
    facts = feed.facts((macro_event("gdp", RELEASE),), RELEASE + 20 * MIN)
    assert facts is not None
    assert facts.releases == ()


def test_a_disabled_summary_reads_no_bars(
    repo: MarketRepo, structure_rules: StructureRules, macro: EngineCfg
) -> None:
    seed(repo, RELEASE, 90)
    off = macro.rule("macro_reaction").model_copy(update={"enabled": False})
    cfg = macro.model_copy(update={"rules": {**macro.rules, "macro_reaction": off}})
    facts = MacroFeed(repo, structure_rules, "BTC", cfg).facts((NFP,), RELEASE + 20 * MIN)
    assert facts is not None
    assert facts.releases == ()


def test_unreadable_bars_do_not_cost_the_reminders(
    repo: MarketRepo, feed: MacroFeed, monkeypatch: pytest.MonkeyPatch
) -> None:
    def locked(*_: object) -> Any:
        raise StorageError("库被锁住了")

    monkeypatch.setattr(repo, "bars_1m", locked)
    facts = feed.facts((NFP,), RELEASE + 20 * MIN)
    assert facts is not None
    assert (facts.events, facts.releases) == ((NFP,), ())
