"""长稳跑：假行情前后接得上、灌库的行数对得上、小规模真跑一遍、预算判断的边界、命令行跑完就收拾干净。"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing
from dataclasses import replace
from itertools import pairwise
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from market.p4.panel_job import load_factors
from market.p4.score_rules import load_bound
from market.p4.storage import P4Store, open_p4_store
from market.ports import (
    BookSource,
    DvolHistorySource,
    FundingSource,
    Klines1mSource,
    KlinesHtfSource,
    OiSource,
    PriceSource,
)
from market.rules.p2 import load_sentinel_rules
from market.runtime import soak
from market.runtime.soak import SoakPlan, main, run_soak
from market.runtime.soak_db import SeedPlan, seed
from market.runtime.soak_report import Budget, RoundStat, SoakReport, percentile, render
from market.runtime.soak_sources import build_soak_sources
from market.runtime.soak_tape import BAR_SERIES, PriceTape, wobble
from market.runtime.testing import ManualClock
from market.runtime.tuning import DAY_MS, HOUR_MS, MINUTE_MS
from market.storage.repo import MarketRepo, open_repo
from quant.outcomes import load_outcome_rules

MONDAY = 1_797_811_200_000
SMALL = SoakPlan(days=2, rounds=3, history_days=1)


@pytest.fixture(scope="module")
def tape() -> PriceTape:
    return PriceTape.build("BTC", MONDAY - 1450 * DAY_MS, MONDAY + 2 * HOUR_MS)


@pytest.fixture(autouse=True)
def _keep_logging(monkeypatch: pytest.MonkeyPatch) -> None:
    """命令自己会改进程级日志级别，测试里不让它改：别的用例要看日志。"""
    monkeypatch.setattr(soak, "configure", lambda _service, *, level: None)


# ---------------------------------------------------------------- 假行情
def test_the_tape_is_repeatable_and_continuous(tape: PriceTape) -> None:
    again = PriceTape.build("BTC", MONDAY - 1450 * DAY_MS, MONDAY + 2 * HOUR_MS)
    bars = [tape.bar("binance", "perp", MONDAY + i * MINUTE_MS) for i in range(61)]
    assert bars == [again.bar("binance", "perp", MONDAY + i * MINUTE_MS) for i in range(61)]
    assert all(a.close == b.open for a, b in pairwise(bars))
    assert all(b.low <= min(b.open, b.close) <= max(b.open, b.close) <= b.high for b in bars)
    assert all(20_000 < price < 500_000 for price in tape.anchors)


def test_only_real_flow_sources_carry_taker_volume(tape: PriceTape) -> None:
    rows = {series: tape.bar(*series, MONDAY) for series in BAR_SERIES}
    assert rows["binance", "perp"].buy_base is not None
    assert rows["bybit", "perp"].buy_base is None
    assert (rows["binance", "mark"].vol_base, rows["binance", "mark"].buy_base) == (0.0, None)


def test_the_tape_refuses_to_invent_prices_outside_its_range(tape: PriceTape) -> None:
    tape.price(tape.end_ms - 1)
    for outside in (tape.start_ms - 1, tape.end_ms):
        with pytest.raises(ValueError, match="不覆盖"):
            tape.price(outside)
    with pytest.raises(ValueError, match="不覆盖"):
        tape.htf("1w", tape.end_ms - DAY_MS)


def test_wobble_spreads_evenly() -> None:
    values = [wobble(n, 5) for n in range(4000)]
    assert all(0 <= value < 1 for value in values)
    assert abs(sum(values) / len(values) - 0.5) < 0.02
    assert values != [wobble(n, 6) for n in range(4000)]


async def test_sources_offer_what_the_real_ones_do(tape: PriceTape) -> None:
    clock = ManualClock(MONDAY + 5_000)
    sources = build_soak_sources(tape, clock)
    kinds = (Klines1mSource, KlinesHtfSource, OiSource, FundingSource, PriceSource, BookSource)
    offered = {c.venue: [isinstance(c, kind) for kind in kinds] for c in sources.rest}
    assert offered == {
        "binance": [True] * 6,
        "binance_coinm": [True, False, True, False, False, False],
        "bybit": [True, False, True, True, True, False],
        "okx": [True, False, True, True, True, False],
        "coinbase": [True, False, False, False, True, True],
    }
    options: Any = sources.options
    assert isinstance(options, DvolHistorySource)
    chain = await options.fetch_chain("BTC")  # type: ignore[attr-defined]
    keys = [(q.expiry_ms, q.strike, q.kind) for q in chain.quotes]
    assert keys == sorted(set(keys))
    assert len(keys) == 13 * 36 * 2
    binance: Any = sources.rest[0]
    weeks = await binance.fetch_klines_htf("perp", "BTC", "1w", 200)
    assert (len(weeks), weeks[-1].open_ms) == (200, MONDAY - 7 * DAY_MS)
    book = await binance.fetch_book("spot", "BTC", 3.0)
    assert book.bids[0].price < book.asks[0].price
    assert [level.price for level in book.bids] == sorted(
        (x.price for x in book.bids), reverse=True
    )


# ---------------------------------------------------------------- 灌库
@pytest.fixture(scope="module")
def filled(
    tape: PriceTape, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[tuple[MarketRepo, P4Store, dict[str, int]]]:
    repo = open_repo(f"sqlite:///{tmp_path_factory.mktemp('soak') / 'market.db'}")
    p4 = open_p4_store(repo, "BTC", MONDAY)
    counts = seed(
        repo, p4, load_bound("scorer_v0_1"), tape, SeedPlan(MONDAY, 2, 1),
        factors=load_factors(None), windows_h=load_outcome_rules().windows_h,
        rule_version="rules-now",
    )  # fmt: skip
    yield repo, p4, counts
    repo.close()


def test_every_minute_of_every_series_is_there(
    filled: tuple[MarketRepo, P4Store, dict[str, int]],
) -> None:
    repo, _p4, counts = filled
    minutes = 2 * 1440
    for name, series in (("bars_1m", 7), ("trade_buckets", 3), ("liq_buckets", 2),
                         ("oi_snaps", 5), ("funding_snaps", 4), ("price_snaps", 5)):  # fmt: skip
        assert counts[name] == minutes * series, name
    assert counts["expiry_stats"] == 2 * 288 * 13
    assert repo.bar_1m_bounds("coinbase", "spot", "BTC") == (
        MONDAY - 2 * DAY_MS,
        MONDAY - MINUTE_MS,
    )
    assert len(repo.liq_buckets("BTC", MONDAY - DAY_MS, MONDAY)) == 2 * 1440


def test_the_panel_has_a_live_part_and_an_older_official_part(
    filled: tuple[MarketRepo, P4Store, dict[str, int]],
) -> None:
    _repo, p4, counts = filled
    factors = load_factors(None).factors
    seedable = sum(1 for spec in factors if spec.seedable)
    assert counts["p4_factor_values"] == len(factors) * 48 + seedable * 6
    start = MONDAY - 2 * DAY_MS
    assert len(p4.factor_row(start)) == len(factors)
    assert len(p4.factor_row(start - 4 * HOUR_MS)) == seedable
    assert p4.factor_row(start - HOUR_MS) == ()
    assert p4.latest_factor_ts() == MONDAY - HOUR_MS


def test_the_latest_score_is_left_for_the_service(
    filled: tuple[MarketRepo, P4Store, dict[str, int]],
) -> None:
    """造出来的分数经不起重算：最近一格留空，由评分任务自己补。"""
    _repo, p4, _counts = filled
    scores = p4.scores(0, MONDAY)
    assert max(item.ts_ms for item in scores) == MONDAY - 8 * HOUR_MS
    assert len(scores) == 2 * 6 - 1


def test_long_replay_samples_reach_back_over_the_older_history(
    filled: tuple[MarketRepo, P4Store, dict[str, int]],
) -> None:
    """导入过长回放的库里有几万行这样的样本，统计时每次都要整份读出来。"""
    _repo, p4, counts = filled
    events, outcomes = p4.replay_outcomes()
    windows = len(load_outcome_rules().windows_h)
    assert len(events) == 6  # 一天的长历史，每 4 小时一条
    assert counts["p4_replay_outcomes"] == len(outcomes) == 6 * windows
    start = MONDAY - 2 * DAY_MS
    assert all(start - DAY_MS <= event.ts_ms < start for event in events)
    assert {event.source for event in events} == {"replay"}


# ---------------------------------------------------------------- 小规模真跑
def _fill_here(folder: Path, plan: SoakPlan) -> float:
    soak._fill(str(folder), plan)
    return 1.5


def _versions_in_use(folder: Path) -> set[str]:
    """灌进去的事件用的是哪些规则版本：不是现行版本的，统计任务整批不看，等于没测到它。"""
    with closing(sqlite3.connect(folder / "market.db")) as raw:
        rows = raw.execute(
            "SELECT rule_version FROM p4_outcome_events WHERE ts_ms < ? "
            "UNION SELECT rule_version FROM p4_replay_outcomes", (SMALL.start_ms,),
        )  # fmt: skip
        return {row[0] for row in rows}


def test_a_small_run_goes_through_the_real_cycle(
    tmp_path: Path, clean_env: pytest.MonkeyPatch
) -> None:
    clean_env.setenv("MARKET_DB_URL", "sqlite:////nonexistent/market.db")  # 环境里的一概不看
    clean_env.setenv("MARKET_RULES_PATH", "/nonexistent/rules.json")
    report = run_soak(tmp_path, SMALL, fill=_fill_here)
    assert [item.ok for item in (report.first, *report.rounds)] == [True] * 4
    assert report.first.at_ms == MONDAY - MINUTE_MS + 5_000  # 三轮里跨过周一零点
    assert [b.at_ms - a.at_ms for a, b in pairwise(report.rounds)] == [MINUTE_MS] * 2
    assert list(report.rounds[0].stages) == [
        "collect", "prepare", "compute", "augment", "publish", "prune",
    ]  # fmt: skip
    assert report.first.blocks > report.rounds[-1].blocks > 0
    assert report.rows["bars_1m"] == 7 * 2 * 1440
    assert report.peak_rss_mb is not None
    assert report.problems() == ()
    assert _versions_in_use(tmp_path) == {load_sentinel_rules().rule_version}
    status = json.loads((tmp_path / "market.status.json").read_text(encoding="utf-8"))
    assert status["publish_ok_1h"] > 0
    assert (tmp_path / "market_raw.db").exists()


# ---------------------------------------------------------------- 预算与报告
def _round(wall_s: float, **changes: Any) -> RoundStat:
    base = RoundStat(
        MONDAY, wall_s, wall_s, 500.0, 7, (), True, {"collect": 0.1, "compute": wall_s}
    )
    return replace(base, **changes)


def _report(walls: list[float], **changes: Any) -> SoakReport:
    base = SoakReport(
        days=220, history_days=0, rows={"bars_1m": 10}, db_mb=1000.0, seed_s=60.0,
        first=_round(400.0), rounds=tuple(_round(w) for w in walls), base_rss_mb=100.0,
        peak_rss_mb=600.0, cores=2, budget=Budget(slowdown=2.0),
    )  # fmt: skip
    return replace(base, **changes)


def test_percentile_picks_a_round_that_happened() -> None:
    values = [float(i) for i in range(1, 21)]
    assert [percentile(values, p) for p in (5, 50, 95, 96, 100)] == [1.0, 10.0, 19.0, 20.0, 20.0]
    assert percentile([3.0], 95) == 3.0
    for bad in ([], [1.0]):
        with pytest.raises(ValueError, match="分位"):
            percentile(bad, 0)


def test_the_budget_is_met_exactly_at_the_line() -> None:
    assert _report([5.0, 5.0, 30.0], peak_rss_mb=1536.0).problems() == ()
    assert "中位数" in _report([5.001] * 3).problems()[0]
    assert "最慢" in _report([1.0, 1.0, 30.01]).problems()[0]
    assert "峰值内存" in _report([1.0], peak_rss_mb=1536.1).problems()[0]


def test_the_first_round_is_judged_on_success_not_on_time() -> None:
    assert _report([1.0]).problems() == ()  # 头一轮 400 秒：重建状态，不进耗时预算
    failed = _round(1.0, failed=("structure",))
    assert "structure" in _report([1.0], first=failed).problems()[0]


def test_what_was_not_measured_or_published_is_not_a_pass() -> None:
    assert _report([1.0], peak_rss_mb=None).problems() == ("读不到本进程的内存",)
    for broken in (_round(1.0, published=False), _round(1.0, blocks=0)):
        assert "1 轮没有" in _report([1.0], rounds=(broken,)).problems()[0]


def test_the_report_says_whether_two_cores_are_enough() -> None:
    good, bad = _report([2.0, 3.0, 9.0]), _report([20.0])
    text = render(good)
    assert "2 核 4 GB 够用" in text
    assert "中位数: 3.00 秒，折算后 6.00 秒" in text
    assert "P95: 9.00 秒" in text
    assert "峰值 600 MB" in text
    assert "00:00 9.00（compute）" in text
    assert "本机 CPU 核数: 2" in text
    assert "不够用" in render(bad)
    assert "读不到" in render(_report([1.0], peak_rss_mb=None))
    found = json.loads(json.dumps(good.as_dict()))
    assert (found["median_s"], found["p95_s"], found["max_s"]) == (3.0, 9.0, 9.0)
    assert found["round_s"] == [2.0, 3.0, 9.0]
    assert list(found["stages_s"]) == ["compute", "collect"]


# ---------------------------------------------------------------- 命令行
type Runner = Callable[[Path, SoakPlan], SoakReport]


@pytest.fixture
def run_with(monkeypatch: pytest.MonkeyPatch) -> Callable[[Runner], None]:
    return lambda runner: monkeypatch.setattr(soak, "run_soak", runner)


def test_the_command_cleans_up_and_reports(
    tmp_path: Path, run_with: Callable[[Runner], None], capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[tuple[bool, SoakPlan]] = []

    def fake(folder: Path, plan: SoakPlan) -> SoakReport:
        (folder / "market.db").write_bytes(b"x")
        seen.append((folder.parent == tmp_path, plan))
        return _report([1.0])

    run_with(fake)
    where = ["--workdir", str(tmp_path)]
    assert main([*where, "--days", "2", "--rounds", "4", "--slowdown", "2.5"]) == 0
    assert seen == [(True, SoakPlan(2, 4, 2300, Budget(slowdown=2.5)))]
    assert list(tmp_path.iterdir()) == []
    assert "够用" in capsys.readouterr().out
    assert main([*where, "--days", "2", "--json", "--keep"]) == 0
    out, err = capsys.readouterr()
    assert json.loads(out)["problems"] == []
    (kept,) = tmp_path.iterdir()
    assert str(kept) in err


def test_over_budget_and_crashes_exit_nonzero_and_still_clean_up(
    tmp_path: Path, run_with: Callable[[Runner], None]
) -> None:
    def crash(_folder: Path, _plan: SoakPlan) -> SoakReport:
        raise RuntimeError("灌库失败")

    for runner in (lambda _folder, _plan: _report([50.0]), crash):
        run_with(runner)
        assert main(["--workdir", str(tmp_path), "--days", "2"]) == 1
        assert list(tmp_path.iterdir()) == []


def test_bad_arguments_and_a_full_disk_are_refused_up_front(
    tmp_path: Path, run_with: Callable[[Runner], None], monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    def never(_folder: Path, _plan: SoakPlan) -> SoakReport:
        raise AssertionError("不该开跑")

    run_with(never)
    for bad in (["--days", "1"], ["--rounds", "0"], ["--slowdown", "0"], ["--slowdown", "nan"],
                ["--history-days", "-1"], ["--workdir", str(tmp_path / "missing")]):  # fmt: skip
        with pytest.raises(SystemExit) as caught:
            main(bad)
        assert caught.value.code == 2
    monkeypatch.setattr("shutil.disk_usage", lambda _path: SimpleNamespace(free=1 << 20))
    assert main(["--workdir", str(tmp_path)]) == 1
    assert "磁盘空间不够" in capsys.readouterr().err


def test_a_failed_fill_process_is_reported(tmp_path: Path) -> None:
    """灌库在另一个进程里做：它失败了，这边要知道，而不是拿一份空库接着跑。"""
    (tmp_path / "taken").write_text("这里已经有一个同名文件", encoding="utf-8")
    with pytest.raises(RuntimeError, match="灌库失败"):
        soak._fill_apart(tmp_path / "taken", SMALL)
