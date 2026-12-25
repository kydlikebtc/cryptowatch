"""4 小时涨跌的参考价：优先用留存的每轮价格，取不到才按 4 小时 K 线估算。"""

from __future__ import annotations

import dataclasses
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import pytest

from common.clock import FixedClock
from contract import SqueezeCandidate, SqueezeRules
from squeeze.attribution import BackfillConfig
from squeeze.past_prices import PAST_TOLERANCE_MS, load_past_prices
from squeeze.scan import run_scan
from squeeze.storage import RoundPrices, SqueezeRepo, create_db_engine
from squeeze.testing import HOUR_MS, FakeCollector, make_klines, make_scenario

FOUR_H = 4 * HOUR_MS
NOW = 1_800_000_000_000 - 1_800_000_000_000 % FOUR_H + HOUR_MS
"""4 小时整点之后 1 小时：K 线这条路只能插值。"""
CFG = BackfillConfig(give_up_h=48.0, max_signals=100)
WEB_COLUMNS = Path(__file__).parents[3] / "web/src/features/squeeze/candidateColumns.tsx"
Key = tuple[str, str]


@pytest.fixture
def repo(tmp_path: Path) -> Iterator[SqueezeRepo]:
    repo = SqueezeRepo(create_db_engine(f"sqlite:///{tmp_path / 'p.db'}"))
    yield repo
    repo.close()


def _keep(repo: SqueezeRepo, at_ms: int, price: float, inst_id: str = "HOTUSDT") -> None:
    repo.archive.save_prices(RoundPrices("binance", at_ms, {inst_id: price}, ()))


# ---------------------------------------------------------------- 取哪一轮


@pytest.mark.parametrize(
    ("off_ms", "found"),
    [
        (0, True),
        (-PAST_TOLERANCE_MS, True),  # 刚好在门槛上仍算
        (PAST_TOLERANCE_MS, True),
        (-PAST_TOLERANCE_MS - 1, False),
        (PAST_TOLERANCE_MS + 1, False),
    ],
)
def test_only_a_round_close_to_four_hours_ago_counts(
    repo: SqueezeRepo, off_ms: int, found: bool
) -> None:
    _keep(repo, NOW - FOUR_H + off_ms, 0.8)
    assert load_past_prices(repo.archive, ["binance"], NOW) == (
        {"binance": {"HOTUSDT": 0.8}} if found else {}
    )


def test_the_nearest_round_wins_and_exchanges_are_separate(repo: SqueezeRepo) -> None:
    _keep(repo, NOW - FOUR_H - 6 * 60_000, 0.7)
    _keep(repo, NOW - FOUR_H + 4 * 60_000, 0.9)
    assert load_past_prices(repo.archive, ["binance", "okx"], NOW) == {"binance": {"HOTUSDT": 0.9}}


def test_the_web_page_states_the_same_tolerance() -> None:
    hint = WEB_COLUMNS.read_text(encoding="utf-8")
    assert f"相差不超过 {PAST_TOLERANCE_MS // 60_000} 分钟" in hint


def test_nothing_kept_yet(repo: SqueezeRepo) -> None:
    assert load_past_prices(repo.archive, ["binance", "okx"], NOW) == {}


@pytest.mark.parametrize(
    "damage", ["UPDATE round_prices SET payload = x'00'", "DROP TABLE round_prices"]
)
def test_unreadable_prices_only_mean_no_reference(
    repo: SqueezeRepo, tmp_path: Path, caplog: pytest.LogCaptureFixture, damage: str
) -> None:
    _keep(repo, NOW - FOUR_H, 0.8)
    with closing(sqlite3.connect(tmp_path / "p.db")) as raw:
        raw.execute(damage)
        raw.commit()
    assert load_past_prices(repo.archive, ["binance"], NOW) == {}
    assert "past_prices_unreadable" in {r.getMessage() for r in caplog.records}


# ---------------------------------------------------------------- 整轮扫描


def _scenario(now_ms: int, price: float = 1.0) -> list[FakeCollector]:
    """两所行情，HOT 另带 4 小时 K 线：4 小时前那一刻按 K 线插值是 0.5。"""
    bars = make_klines(now_ms - now_ms % FOUR_H - 2 * FOUR_H, [0.5, 0.5], step_ms=FOUR_H)
    return [
        dataclasses.replace(
            c,
            universe=tuple(dataclasses.replace(m, price=price) for m in c.universe),
            deep=tuple(
                dataclasses.replace(d, klines_4h=bars if d.inst_id.startswith("HOT") else ())
                for d in c.deep
            ),
        )
        for c in make_scenario(now_ms)
    ]


async def _round(
    repo: SqueezeRepo, rules: SqueezeRules, now_ms: int, price: float = 1.0
) -> dict[Key, SqueezeCandidate]:
    result = await run_scan(_scenario(now_ms, price), repo, rules, FixedClock(now_ms), CFG)
    return {(c.exchange, c.sym): c for c in result.squeeze.candidates}


async def test_a_later_round_measures_against_the_kept_price(
    repo: SqueezeRepo, rules: SqueezeRules, tmp_path: Path
) -> None:
    first = await _round(repo, rules, NOW, price=0.8)
    assert first["binance", "HOT"].chg_4h_pct == pytest.approx(60.0)  # 没有留存：0.8 ÷ 0.5，估算
    assert first["binance", "PUMP"].chg_4h_pct is None  # 也没有 K 线：留空，不写 0

    # 重启一次照样取得到
    again = SqueezeRepo(create_db_engine(f"sqlite:///{tmp_path / 'p.db'}"))
    later = await _round(again, rules, NOW + FOUR_H + 5 * 60_000)
    again.close()
    assert {k: c.chg_4h_pct for k, c in later.items()} == {
        ("binance", "HOT"): 25.0,  # 1.0 ÷ 0.8，不再是 1.0 ÷ 0.5
        ("okx", "HOT"): 25.0,
        ("binance", "PUMP"): 25.0,
    }


async def test_a_contract_not_listed_back_then_is_still_estimated(
    repo: SqueezeRepo, rules: SqueezeRules, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("INFO")
    _keep(repo, NOW - FOUR_H, 0.8, "PUMPUSDT")
    found = await _round(repo, rules, NOW)
    assert found["binance", "PUMP"].chg_4h_pct == 25.0
    assert found["binance", "HOT"].chg_4h_pct == 100.0
    scanned = {
        vars(r)["ctx"]["exchange"]: vars(r)["ctx"]
        for r in caplog.records
        if r.getMessage() == "exchange_scanned"
    }
    counts = ("chg_4h_from_rounds", "chg_4h_estimated")
    assert [scanned["binance"][name] for name in counts] == [1, 1]
    assert [scanned["okx"][name] for name in counts] == [0, 1]


async def test_the_reference_price_never_touches_the_score(
    repo: SqueezeRepo, rules: SqueezeRules
) -> None:
    before = await _round(repo, rules, NOW)
    _keep(repo, NOW - FOUR_H, 0.01)
    after = await _round(repo, rules, NOW)
    assert after["binance", "HOT"].chg_4h_pct != before["binance", "HOT"].chg_4h_pct
    same = [(c.squeeze_score, c.stage_code, c.trigger_hits) for c in before.values()]
    assert [(c.squeeze_score, c.stage_code, c.trigger_hits) for c in after.values()] == same
