"""原始快照归档：到期才存、重算期权块逐值一致、归档出任何问题都不影响出块。"""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import threading
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from market import raw_replay
from market.calc.options import build_options_block
from market.config import Settings
from market.domain import BookLevel, BookSnap, DvolPoint, OptionChain, OptionQuote
from market.rules import MarketRules
from market.runtime.cycle import Cadences, Service
from market.runtime.raw_archive import (
    ArchivePlan,
    RawArchiver,
    book_key,
    build_raw_archiver,
    chain_key,
    rebuild_options,
    restore_book,
)
from market.runtime.testing import FakeOptions, ManualClock
from market.runtime.tuning import DAY_MS, HOUR_MS, MINUTE_MS, Tuning
from market.storage import StorageError
from market.storage.raw import RawArchive, RawSnapshot
from market.storage.repo import MarketRepo
from publish import Publisher

from .conftest import NOW_MS, Relay, Venues

PLAN = ArchivePlan(
    interval_ms=HOUR_MS, keep_ms=2 * DAY_MS, slack_ms=30_000, dvol_stale_ms=15 * MINUTE_MS,
    fresh_ms=3 * MINUTE_MS,
)  # fmt: skip
OPTIONS = frozenset({"options", "market"})
OTHERS = frozenset({"market"})


class RichOptions(FakeOptions):
    """两个到期日、多档行权价、隐波有缺：重算要把每个字段都还原对。"""

    async def fetch_chain(self, symbol: str) -> OptionChain:
        now_ms = self.clock.now_ms()
        quotes = tuple(
            OptionQuote(
                f"{symbol}-{days}-{strike}-{kind[0].upper()}", now_ms + days * DAY_MS + 12_345,
                float(strike), kind, 7.1 + strike / 9_999, 1.0,
                None if strike == 90_000 else 50.3 + days / 7, 97_000.0 + days / 3,
            )
            for days in (3, 30)
            for strike in range(80_000, 116_000, 5_000)
            for kind in ("call", "put")
        )  # fmt: skip
        return OptionChain(self.venue, symbol, now_ms, 97_001.37, quotes)


@pytest.fixture
def path(tmp_path: Path) -> Path:
    return tmp_path / "market_raw.db"


@pytest.fixture
def archive(path: Path) -> Iterator[RawArchive]:
    store = RawArchive(f"sqlite:///{path}")
    yield store
    store.close()


@pytest.fixture(autouse=True)
def quiet_command(monkeypatch: pytest.MonkeyPatch) -> None:
    """命令入口会给根日志器装处理器；测试里不装，免得它捏着已经关掉的输出流。"""
    monkeypatch.setattr(raw_replay, "configure", lambda _service: None)


def _archiver(
    archive: RawArchive, repo: MarketRepo, rules: MarketRules, *, retry_s: float = 300.0
) -> RawArchiver:
    return RawArchiver(archive, repo, "BTC", rules.rule_version, PLAN, retry_s=retry_s)


async def _run(archiver: RawArchiver, now_ms: int, computed: frozenset[str] = OPTIONS) -> None:
    archiver.after_cycle(now_ms, computed)
    assert archiver._task is not None
    await archiver._task


def _book(venue: str, ts_ms: int) -> BookSnap:
    return BookSnap(
        venue, "spot", "BTC", ts_ms,  # type: ignore[arg-type]
        (BookLevel(96_999.99, 0.1 + 0.2), BookLevel(96_990.0, 1.0)),
        (BookLevel(97_000.01, 3.3),), 3.0, 2.4149,
    )  # fmt: skip


async def _seed(repo: MarketRepo, ts_ms: int) -> OptionChain:
    chain = await RichOptions("deribit", ManualClock(ts_ms)).fetch_chain("BTC")
    repo.save_option_chain(chain)
    repo.insert_dvol(DvolPoint("BTC", ts_ms, 48.57))
    repo.insert_book(_book("binance", ts_ms))
    repo.insert_book(_book("coinbase", ts_ms))
    return chain


def _count(path: Path) -> dict[tuple[str, str], int]:
    with sqlite3.connect(path) as conn:
        rows = conn.execute("SELECT kind, venue, count(*) FROM raw_snapshots GROUP BY 1, 2")
        return {(kind, venue): n for kind, venue, n in rows}


def _logged(caplog: pytest.LogCaptureFixture, event: str) -> list[dict[str, Any]]:
    return [r.ctx for r in caplog.records if r.getMessage() == event]  # type: ignore[attr-defined]


# ------------------------------------------------------------ 存什么、什么时候存
async def test_the_chain_and_both_books_are_kept(
    archive: RawArchive, repo: MarketRepo, rules: MarketRules, caplog: pytest.LogCaptureFixture
) -> None:
    await _seed(repo, NOW_MS - 5_000)
    with caplog.at_level(logging.INFO):
        await _run(_archiver(archive, repo, rules), NOW_MS)
    for key in (chain_key("BTC"), book_key("binance", "BTC"), book_key("coinbase", "BTC")):
        got = archive.load(key, NOW_MS)
        assert got is not None
        assert (got.ts_ms, got.saved_ms) == (NOW_MS - 5_000, NOW_MS)
        assert key.venue in got.source
    snapshot = archive.load(book_key("coinbase", "BTC"), NOW_MS)
    assert snapshot is not None
    assert restore_book(snapshot) == _book("coinbase", NOW_MS - 5_000)
    [log] = _logged(caplog, "raw_archived")
    assert set(log["bytes"]) == {"option_chain.deribit", "book.binance", "book.coinbase"}


async def test_each_series_is_kept_once_per_interval(
    archive: RawArchive, repo: MarketRepo, rules: MarketRules, path: Path
) -> None:
    archiver = _archiver(archive, repo, rules)
    for minute in (0, 5, 55, 59, 60, 65, 120):
        now_ms = NOW_MS + minute * MINUTE_MS
        await _seed(repo, now_ms)
        await _run(archiver, now_ms)
    assert set(_count(path).values()) == {3}  # 0、60、120 分各一份


async def test_half_a_cycle_early_counts_as_due(
    archive: RawArchive, repo: MarketRepo, rules: MarketRules, path: Path
) -> None:
    archiver = _archiver(archive, repo, rules)
    for offset in (0, HOUR_MS - 30_001):
        await _seed(repo, NOW_MS + offset)
        await _run(archiver, NOW_MS + offset)
    assert set(_count(path).values()) == {1}
    await _seed(repo, NOW_MS + HOUR_MS - 30_000)
    await _run(archiver, NOW_MS + HOUR_MS - 30_000)
    assert set(_count(path).values()) == {2}


async def test_the_chain_waits_for_a_round_that_computes_the_options_block(
    archive: RawArchive, repo: MarketRepo, rules: MarketRules, path: Path
) -> None:
    archiver = _archiver(archive, repo, rules)
    await _seed(repo, NOW_MS)
    await _run(archiver, NOW_MS, OTHERS)
    assert ("option_chain", "deribit") not in _count(path)
    await _run(archiver, NOW_MS + MINUTE_MS, OPTIONS)
    assert _count(path)[("option_chain", "deribit")] == 1


async def test_a_restart_carries_on_from_the_last_one(
    archive: RawArchive, repo: MarketRepo, rules: MarketRules, path: Path
) -> None:
    await _seed(repo, NOW_MS)
    await _run(_archiver(archive, repo, rules), NOW_MS)
    await _seed(repo, NOW_MS + 10 * MINUTE_MS)
    await _run(_archiver(archive, repo, rules), NOW_MS + 10 * MINUTE_MS)
    assert set(_count(path).values()) == {1}


async def test_a_clock_that_stepped_back_does_not_stop_the_archive(
    archive: RawArchive, repo: MarketRepo, rules: MarketRules, path: Path
) -> None:
    archiver = _archiver(archive, repo, rules)
    await _seed(repo, NOW_MS)
    await _run(archiver, NOW_MS)
    earlier = NOW_MS - 5 * HOUR_MS
    repo.insert_book(_book("binance", earlier))
    await _run(archiver, earlier, OPTIONS)
    assert archive.last_saved_ms(chain_key("BTC")) is not None
    assert archiver._saved_ms[chain_key("BTC")] == earlier


async def test_stale_books_are_not_kept_as_current(
    archive: RawArchive, repo: MarketRepo, rules: MarketRules, path: Path
) -> None:
    await _seed(repo, NOW_MS)
    await _run(_archiver(archive, repo, rules), NOW_MS + 3 * MINUTE_MS + 1)
    assert _count(path) == {("option_chain", "deribit"): 1}


async def test_nothing_collected_yet(
    archive: RawArchive, repo: MarketRepo, rules: MarketRules, path: Path
) -> None:
    await _run(_archiver(archive, repo, rules), NOW_MS)
    assert _count(path) == {}


async def test_old_ones_are_cleaned_up(
    archive: RawArchive, repo: MarketRepo, rules: MarketRules, path: Path
) -> None:
    archiver = _archiver(archive, repo, rules)
    for day in range(4):
        await _seed(repo, NOW_MS + day * DAY_MS)
        await _run(archiver, NOW_MS + day * DAY_MS)
    assert set(_count(path).values()) == {3}  # 保留 2 天：最老的那份已过线，刚好在线上的留着


# ------------------------------------------------------------ 重算
async def test_the_published_options_block_can_be_rebuilt_exactly(
    venues: Venues, repo: MarketRepo, rules: MarketRules, clock: ManualClock,
    publisher: Publisher, relay: Relay, archive: RawArchive, path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    """走一遍真正的一轮：发布出去的期权块，事后从归档取回那份链重算，逐值一致。"""
    venues.deribit = RichOptions("deribit", clock)
    archiver = _archiver(archive, repo, rules)
    service = Service(
        sources=venues.sources(), store=repo, rules=rules, clock=clock, publisher=publisher,
        cadences=Cadences(60, 300, 3600), symbol="BTC", book_depth_pct=3.0, stablecoin_days=14,
        tuning=Tuning(catchup_max_min=30), archive=archiver.after_cycle,
    )  # fmt: skip
    await service.run_cycle()
    assert archiver._task is not None
    await archiver._task
    at_ms = clock.now_ms()
    published = next(b["payload"] for b in relay.blocks if b["block"] == "options")
    assert published["dvol"] is not None

    # 之后行情继续走：库里的期权链早被覆盖了
    clock.advance(20 * MINUTE_MS)
    await service.run_cycle()
    await archiver._task
    snapshot = archive.load(chain_key("BTC"), at_ms)
    assert snapshot is not None
    assert json.loads(rebuild_options(snapshot, rules).model_dump_json()) == published

    code = raw_replay.main(["--at", _iso(at_ms), "--db", f"sqlite:///{path}"])
    assert code == 0
    assert json.loads(capsys.readouterr().out) == published


async def test_the_block_is_rebuilt_as_of_the_round_not_as_of_the_quote(
    archive: RawArchive, repo: MarketRepo, rules: MarketRules
) -> None:
    """期权链总比计算晚不了多少、但不相等：剩余时间等字段要按当时那一轮的「现在」算。"""
    chain = await _seed(repo, NOW_MS)
    round_ms = NOW_MS + 4 * MINUTE_MS
    await _run(_archiver(archive, repo, rules), round_ms)
    snapshot = archive.load(chain_key("BTC"), round_ms)
    assert snapshot is not None
    dvol = repo.latest_dvol("BTC")
    then, quoted = (
        build_options_block(chain, dvol, at, rules.options, rules.rule_version)
        for at in (round_ms, NOW_MS)
    )
    assert then != quoted
    assert rebuild_options(snapshot, rules) == then


async def test_a_stale_dvol_is_left_out_just_like_in_the_block(
    archive: RawArchive, repo: MarketRepo, rules: MarketRules
) -> None:
    await _seed(repo, NOW_MS)
    late = NOW_MS + PLAN.dvol_stale_ms + 1
    chain = await RichOptions("deribit", ManualClock(late)).fetch_chain("BTC")
    repo.save_option_chain(chain)
    await _run(_archiver(archive, repo, rules), late)
    snapshot = archive.load(chain_key("BTC"), late)
    assert snapshot is not None
    assert snapshot.body["dvol"] is None
    assert rebuild_options(snapshot, rules).dvol is None


async def test_rebuilding_under_other_rules_says_so(
    archive: RawArchive, repo: MarketRepo, rules: MarketRules, caplog: pytest.LogCaptureFixture
) -> None:
    await _seed(repo, NOW_MS)
    await _run(_archiver(archive, repo, rules), NOW_MS)
    snapshot = archive.load(chain_key("BTC"), NOW_MS)
    assert snapshot is not None
    rebuild_options(snapshot, rules)
    assert not _logged(caplog, "raw_options_rebuilt_with_other_rules")
    rebuild_options(snapshot, rules.model_copy(update={"rule_version": "别的版本"}))
    assert _logged(caplog, "raw_options_rebuilt_with_other_rules")


# ------------------------------------------------------------ 出问题时
class _Broken(RawArchive):
    def __init__(self, error: Exception) -> None:
        super().__init__("sqlite:///unused.db")
        self.error: Exception | None = error
        self.tries = 0

    def last_saved_ms(self, key: Any) -> int | None:
        self.tries += 1
        if self.error is not None:
            raise self.error
        return None

    def save(self, snapshot: RawSnapshot) -> int:
        return 1

    def prune_before(self, cutoff_ms: int) -> int:
        return 0


@pytest.mark.parametrize("error", [StorageError("database or disk is full"), RuntimeError("怪")])
async def test_failures_are_logged_and_retried_after_a_pause(
    repo: MarketRepo, rules: MarketRules, error: Exception, caplog: pytest.LogCaptureFixture
) -> None:
    await _seed(repo, NOW_MS)
    broken = _Broken(error)
    archiver = _archiver(broken, repo, rules)
    with caplog.at_level(logging.INFO):
        await _run(archiver, NOW_MS)
        await _run(archiver, NOW_MS + 299_999)
        assert broken.tries == 1
        broken.error = None
        await _run(archiver, NOW_MS + 300_000)
    assert _logged(caplog, "raw_archive_failed")[0]["error"] == type(error).__name__
    assert broken.tries > 1
    assert _logged(caplog, "raw_archived")


async def test_the_pause_does_not_last_forever_after_a_clock_step(
    repo: MarketRepo, rules: MarketRules
) -> None:
    await _seed(repo, NOW_MS)
    broken = _Broken(StorageError("满"))
    archiver = _archiver(broken, repo, rules)
    await _run(archiver, NOW_MS)
    await _run(archiver, NOW_MS - HOUR_MS)
    assert broken.tries == 2


@pytest.mark.parametrize("problem", ["full", "locked", "folder"])
async def test_a_cycle_publishes_as_usual_while_the_archive_is_broken(
    venues: Venues, repo: MarketRepo, rules: MarketRules, clock: ManualClock,
    publisher: Publisher, relay: Relay, tmp_path: Path, problem: str,
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """真的把归档库弄坏（写满、被别的进程锁住、目录其实是个文件），一轮照常出齐六个块。"""
    monkeypatch.setattr("market.storage.raw._BUSY_TIMEOUT_MS", 50)
    target = tmp_path / "raw.db"
    other: sqlite3.Connection | None = None
    if problem == "full":
        monkeypatch.setattr("market.storage.raw._pragmas", _tiny_disk)
    elif problem == "locked":
        RawArchive(f"sqlite:///{target}").last_saved_ms(chain_key("BTC"))
        other = sqlite3.connect(target, isolation_level=None)
        other.execute("BEGIN IMMEDIATE")
    else:
        target.write_text("不是目录")
        target = target / "raw.db"
    archive = RawArchive(f"sqlite:///{target}")
    archiver = _archiver(archive, repo, rules)
    venues.deribit = RichOptions("deribit", clock)
    service = Service(
        sources=venues.sources(), store=repo, rules=rules, clock=clock, publisher=publisher,
        cadences=Cadences(60, 300, 3600), symbol="BTC", book_depth_pct=3.0, stablecoin_days=14,
        tuning=Tuning(catchup_max_min=30), archive=archiver.after_cycle,
    )  # fmt: skip
    with caplog.at_level(logging.INFO):
        report = await service.run_cycle()
        assert archiver._task is not None
        await archiver._task
    assert report.ok
    assert len(relay.names()) == 6
    assert _logged(caplog, "raw_archive_failed")
    await archiver.aclose()
    if other is not None:
        other.close()


def _tiny_disk(dbapi_connection: Any, _record: object) -> None:
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA max_page_count = 2")
    cursor.close()


async def test_a_slow_archive_is_not_waited_for_nor_piled_up(
    repo: MarketRepo, rules: MarketRules, caplog: pytest.LogCaptureFixture
) -> None:
    await _seed(repo, NOW_MS)
    gate = threading.Event()

    class Slow(_Broken):
        def last_saved_ms(self, key: Any) -> int | None:
            self.tries += 1
            gate.wait(5)
            return None

    slow = Slow(StorageError("用不到"))
    archiver = _archiver(slow, repo, rules)
    archiver.after_cycle(NOW_MS, OPTIONS)
    await asyncio.sleep(0.01)
    archiver.after_cycle(NOW_MS + MINUTE_MS, OPTIONS)  # 立刻返回，不再起第二个
    assert _logged(caplog, "raw_archive_still_busy")
    await archiver.aclose(timeout_s=0.01)
    assert _logged(caplog, "raw_archive_abandoned")
    gate.set()


async def test_closing_waits_for_the_one_in_flight(
    archive: RawArchive, repo: MarketRepo, rules: MarketRules, path: Path
) -> None:
    await _seed(repo, NOW_MS)
    archiver = _archiver(archive, repo, rules)
    archiver.after_cycle(NOW_MS, OPTIONS)
    await archiver.aclose()
    assert len(_count(path)) == 3
    await _archiver(archive, repo, rules).aclose()  # 一次都没用过也能关


# ------------------------------------------------------------ 装配与命令行
def test_it_is_built_from_the_settings(
    repo: MarketRepo, rules: MarketRules, clean_env: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    clean_env.setenv("RELAY_INGEST_SECRET", "x")
    settings = Settings()
    off = settings.model_copy(update={"raw_archive_db_url": None})
    assert build_raw_archiver(off, repo, rules, Tuning()) is None
    archiver = build_raw_archiver(settings, repo, rules, Tuning())
    assert archiver is not None
    assert archiver._plan == ArchivePlan(
        interval_ms=HOUR_MS, keep_ms=400 * DAY_MS, slack_ms=30_000,
        dvol_stale_ms=15 * MINUTE_MS, fresh_ms=3 * MINUTE_MS,
    )  # fmt: skip


def _iso(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, UTC).isoformat()


async def test_the_command_prints_an_order_book(
    archive: RawArchive, repo: MarketRepo, rules: MarketRules, path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    await _seed(repo, NOW_MS)
    await _run(_archiver(archive, repo, rules), NOW_MS)
    args = ["--at", _iso(NOW_MS).replace("+00:00", ""), "--db", f"sqlite:///{path}"]
    assert raw_replay.main([*args, "--book", "coinbase"]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["bids"][0] == {"price": 96_999.99, "qty_base": 0.1 + 0.2}


def _bad_db(path: Path) -> list[str]:
    return ["--at", "2026-12-25T00:00", "--db", f"sqlite:///{path}"]


async def test_the_command_fails_plainly(
    archive: RawArchive, repo: MarketRepo, rules: MarketRules, path: Path, tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    missing = tmp_path / "none.db"
    assert raw_replay.main(_bad_db(missing)) == 1
    assert not missing.exists()  # 只读的命令不许顺手建一个空库
    await _seed(repo, NOW_MS)
    await _run(_archiver(archive, repo, rules), NOW_MS)
    before = ["--at", _iso(NOW_MS - DAY_MS), "--db", f"sqlite:///{path}"]
    assert raw_replay.main(before) == 1
    assert capsys.readouterr().out == ""
