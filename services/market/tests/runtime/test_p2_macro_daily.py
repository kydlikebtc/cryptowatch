"""日度宏观数据的取数：从哪里读、读多长、没有表 / 读失败时怎么办、日志只说一次。"""

from __future__ import annotations

import logging
from typing import Any

import pytest

from market.domain import StablecoinCap
from market.p4.macro.pulls import LOSS_METRIC
from market.p4.storage import P4Store, open_p4_store
from market.rules.macro_sentinels import load_macro_sentinel_rules
from market.rules.structure_model import StructureRules
from market.runtime.p2.macro_daily import DailyFeed
from market.runtime.p2.macro_feed import MacroFeed
from market.sentinel.types import EngineCfg
from market.storage import StorageError
from market.storage.repo import MarketRepo
from quant.series import Point

from .p2_fakes import DAY, HOUR, MIN, T0

NOW = T0 + 200 * DAY + 5 * HOUR
TODAY = T0 + 200 * DAY
MODULE = "market.runtime.p2.macro_daily"


@pytest.fixture
def macro(sentinel_cfg: EngineCfg) -> EngineCfg:
    return load_macro_sentinel_rules(sentinel_cfg)


@pytest.fixture
def store(repo: MarketRepo) -> P4Store:
    return open_p4_store(repo, "BTC", T0)


def named(caplog: pytest.LogCaptureFixture, event: str) -> list[dict[str, Any]]:
    return [r.ctx for r in caplog.records if r.getMessage() == event]  # type: ignore[attr-defined]


def add_loss(store: P4Store, count: int, *, seen_ms: int = NOW - HOUR) -> None:
    """到昨天为止连续 `count` 天，值就是「往前第几天」。"""
    rows = [Point(TODAY - back * DAY, seen_ms, float(back), None) for back in range(count, 0, -1)]
    store.insert_points({LOSS_METRIC: rows})


def add_caps(repo: MarketRepo, count: int) -> None:
    """到**今天**为止连续 `count` 天（数据源的最后一点就是当天）。"""
    repo.upsert_stablecoin_caps(
        [StablecoinCap(TODAY - back * DAY, 3e11 + back) for back in range(count)]
    )


def without(macro: EngineCfg, *rule_ids: str) -> EngineCfg:
    off = {
        rule_id: macro.rule(rule_id).model_copy(update={"enabled": False}) for rule_id in rule_ids
    }
    return macro.model_copy(update={"rules": {**macro.rules, **off}})


def test_both_series_come_back_in_day_order_and_long_enough(
    repo: MarketRepo, store: P4Store, macro: EngineCfg
) -> None:
    add_loss(store, 150)
    add_caps(repo, 60)
    daily = DailyFeed(repo, "BTC", macro)
    loss, caps = daily.loss(NOW), daily.caps(NOW)
    assert [p.day_ms for p in loss] == sorted(p.day_ms for p in loss)
    assert (loss[-1].day_ms, loss[-1].value) == (TODAY - DAY, 1.0)
    # 最旧的可报日（结束不超过 3 天）往前还要有 90 天基线
    assert loss[0].day_ms <= TODAY - (3 + 90) * DAY
    assert len(loss) <= 95  # 补来的历史可得时刻都很新，更早的数据日仍要按日期截掉
    assert (caps[-1].day_ms, caps[-1].value) == (TODAY, 3e11)
    assert caps[0].day_ms <= TODAY - (3 + 7) * DAY


def test_points_seen_later_than_this_round_are_not_used(
    repo: MarketRepo, store: P4Store, macro: EngineCfg
) -> None:
    add_loss(store, 5, seen_ms=NOW + 1)
    assert DailyFeed(repo, "BTC", macro).loss(NOW) == ()
    assert len(DailyFeed(repo, "BTC", macro).loss(NOW + 1)) == 5


def test_without_the_p4_tables_nothing_is_read_and_nothing_fails(
    repo: MarketRepo, macro: EngineCfg, caplog: pytest.LogCaptureFixture
) -> None:
    daily = DailyFeed(repo, "BTC", macro)
    with caplog.at_level(logging.INFO):
        assert [daily.loss(NOW + i * MIN) for i in range(3)] == [(), (), ()]
        assert "db_read_failed" not in caplog.messages  # 没有表不是故障
        add_loss(open_p4_store(repo, "BTC", T0), 5)  # P4 后来启用了：不必重启就能读到
        assert len(daily.loss(NOW + 3 * MIN)) == 5


def test_an_unreadable_series_costs_only_itself_and_is_said_once(
    repo: MarketRepo, store: P4Store, macro: EngineCfg, monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    add_loss(store, 5)

    def locked(*_: object) -> Any:
        raise StorageError("库被锁住了")

    daily = DailyFeed(repo, "BTC", macro)
    with monkeypatch.context() as broken, caplog.at_level(logging.INFO, logger=MODULE):
        broken.setattr(repo, "stablecoin_caps", locked)
        for minute in range(3):
            assert daily.caps(NOW + minute * MIN) == ()
            assert len(daily.loss(NOW + minute * MIN)) == 5
    assert len(named(caplog, "macro_daily_read_failed")) == 1
    add_caps(repo, 3)
    with caplog.at_level(logging.INFO, logger=MODULE):
        assert len(daily.caps(NOW + 4 * MIN)) == 3
    (ready,) = [
        ctx for ctx in named(caplog, "macro_daily_ready") if ctx["rule"] == "stablecoin_shift"
    ]
    assert (ready["days"], ready["latest_day_ms"]) == (3, TODAY)


def test_disabled_rules_read_nothing(repo: MarketRepo, store: P4Store, macro: EngineCfg) -> None:
    add_loss(store, 5)
    add_caps(repo, 5)
    daily = DailyFeed(repo, "BTC", without(macro, "onchain_loss", "stablecoin_shift"))
    assert (daily.loss(NOW), daily.caps(NOW)) == ((), ())
    assert DailyFeed(repo, "BTC", None).loss(NOW) == ()


# ---------------------------------------------------------------- 与日历合在一起
def test_daily_data_alone_is_enough_for_the_group_to_run(
    repo: MarketRepo, structure_rules: StructureRules, macro: EngineCfg
) -> None:
    """稳定币市值是主循环采的：P4 没启用、没有日历时，这条规则照样能算。"""
    feed = MacroFeed(repo, structure_rules, "BTC", macro)
    assert feed.facts(None, NOW) is None
    add_caps(repo, 12)
    facts = feed.facts(None, NOW)
    assert facts is not None
    assert (facts.events, facts.releases, facts.onchain_loss) == ((), (), ())
    assert len(facts.stablecoin_caps) >= 11
