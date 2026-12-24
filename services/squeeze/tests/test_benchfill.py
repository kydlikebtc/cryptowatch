"""给旧信号补算同期基准：重建名单、只填空着的、断网重试、限速。"""

from __future__ import annotations

import dataclasses
import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from contract import Exchange, SqueezeRules
from squeeze import benchfill as mod
from squeeze.benchfill import FillReport, benchfill, plan_batches
from squeeze.collectors import CollectorSettings
from squeeze.domain import Kline, MarketRow
from squeeze.storage import (
    Benchmark,
    BenchmarkGap,
    OutcomeValues,
    RoundPrices,
    RunRecord,
    SignalDraft,
    SqueezeRepo,
    create_db_engine,
)
from squeeze.testing import FakeCollector, inst_id_for, make_market

M15 = 900_000
HOUR_MS = 3_600_000
DAY_MS = 24 * HOUR_MS
T0 = 1_800_000_000_000 // DAY_MS * DAY_MS
T = T0 + 5 * 60_000  # 落在一根 15 分钟 K 线的三分之一处


@pytest.fixture
def repo(tmp_path: Path) -> Iterator[SqueezeRepo]:
    repo = SqueezeRepo(create_db_engine(f"sqlite:///{tmp_path / 'f.db'}"))
    yield repo
    repo.close()


def _outcome(
    repo: SqueezeRepo,
    exchange: Exchange = "binance",
    *,
    at_ms: int = T,
    windows: Sequence[int] = (4, 24),
    known: Benchmark | None = None,
) -> int:
    run_id = repo.save_run(RunRecord(at_ms, at_ms, "v0.1", 1, 1, 1, 1, ()))
    draft = SignalDraft(exchange, "M0", "M0USDT", "STEALTH", 50, 1.0, at_ms, "{}")
    (signal_id,) = repo.insert_signals(run_id, [draft])
    for w in windows:
        repo.save_outcome(signal_id, w, OutcomeValues(1.0, 2.0, -1.0, at_ms, known or Benchmark()))
    return signal_id


def _bars(start_price: float, end_price: float, *, vol: float = 1e6) -> tuple[Kline, ...]:
    """触发前一天到之后一天的 K 线；触发那根由 `start_price` 开盘，之后停在 `end_price`。"""
    before = [
        Kline(T0 - (96 - i) * M15, start_price, start_price, start_price, start_price, vol)
        for i in range(96)
    ]
    first = Kline(T0, start_price, end_price, start_price, end_price, vol)
    after = [
        Kline(T0 + i * M15, end_price, end_price, end_price, end_price, vol) for i in range(1, 97)
    ]
    return (*before, first, *after)


def _collector(count: int = 12, *, name: Exchange = "binance") -> FakeCollector:
    btc = "BTCUSDT" if name == "binance" else "BTC-USDT-SWAP"
    ids = [inst_id_for(name, f"M{i}") for i in range(count)]
    return FakeCollector(
        name=name,
        universe=(
            MarketRow(name, "BTC", btc, 1.0, 0.0, 1.0),
            *(make_market(name, f"M{i}") for i in range(count)),
        ),
        klines={btc: _bars(100.0, 103.0, vol=1.0), **{i: _bars(1.0, 1.3) for i in ids}},
    )


@dataclass
class _Naps:
    """记下歇了几次，不真的等。"""

    taken: list[float] = field(default_factory=list)

    async def __call__(self, seconds: float) -> None:
        self.taken.append(seconds)


def _benchmarks(repo: SqueezeRepo) -> list[dict[int, Benchmark]]:
    return [{w: o.benchmark for w, o in s.outcomes} for s in repo.recent_signals(10)]


async def test_old_signals_get_both_benchmarks(repo: SqueezeRepo, rules: SqueezeRules) -> None:
    _outcome(repo)
    collector = _collector()
    report = await benchfill(repo, [collector], rules.prefilter)
    assert report == FillReport(gaps=2, completed=2)
    # 触发时刻在那根 K 线的三分之一处：BTC 起点按 100→103 插值为 101，同所按 1→1.3 插值为 1.1
    want = Benchmark(round((103 / 101 - 1) * 100, 4), round((1.3 / 1.1 - 1) * 100, 4), 12)
    assert _benchmarks(repo) == [{4: want, 24: want}]
    fetches = [c for c in collector.calls if c[0] == "fetch_klines_15m"]
    assert len(fetches) == 13  # 一个合约一次，覆盖全部窗口


async def test_running_again_changes_nothing(repo: SqueezeRepo, rules: SqueezeRules) -> None:
    _outcome(repo)
    await benchfill(repo, [_collector()], rules.prefilter)
    before = _benchmarks(repo)
    idle = _collector()
    assert await benchfill(repo, [idle], rules.prefilter) == FillReport()
    assert (_benchmarks(repo), idle.calls) == (before, [])  # 没有缺口就一个请求都不发


async def test_known_values_are_kept(repo: SqueezeRepo, rules: SqueezeRules) -> None:
    _outcome(repo, windows=(4,), known=Benchmark(btc_ret_pct=7.0))
    await benchfill(repo, [_collector()], rules.prefilter)
    (found,) = _benchmarks(repo)
    assert found[4].btc_ret_pct == 7.0
    assert found[4].peers_n == 12


async def test_members_are_chosen_as_of_the_trigger(repo: SqueezeRepo, rules: SqueezeRules) -> None:
    """成交额按触发前一天算：现在放量、当时没量的合约不算在内。"""
    _outcome(repo, windows=(4,))
    collector = _collector()
    quiet = _bars(1.0, 9.0, vol=10.0)
    collector.klines = {**collector.klines, "M3USDT": quiet}
    await benchfill(repo, [collector], rules.prefilter)
    (found,) = _benchmarks(repo)
    assert found[4].peers_n == 11
    assert found[4].peers_ret_pct == round((1.3 / 1.1 - 1) * 100, 4)


async def test_volume_after_the_trigger_is_not_seen(repo: SqueezeRepo, rules: SqueezeRules) -> None:
    """触发之后才放的量当时看不到，触发所在的那根也还没走完：都不能让合约入围。"""
    _outcome(repo, windows=(4,))
    collector = _collector()
    burst = tuple(
        dataclasses.replace(k, vol_usd=10.0 if k.open_ms < T0 else 1e9) for k in _bars(1.0, 9.0)
    )
    collector.klines = {**collector.klines, "M3USDT": burst}
    await benchfill(repo, [collector], rules.prefilter)
    (found,) = _benchmarks(repo)
    assert found[4].peers_n == 11


async def test_kept_member_list_is_preferred(repo: SqueezeRepo, rules: SqueezeRules) -> None:
    """停机跨过窗口末端的信号：触发那一轮有留存，就用当时的名单与价格，也不必多拉一天。"""
    _outcome(repo, windows=(4,))
    members = tuple(f"M{i}USDT" for i in range(10))
    prices = {**dict.fromkeys(members, 1.0), "BTCUSDT": 100.0}
    repo.archive.save_prices(RoundPrices("binance", T, prices, members))
    collector = _collector()
    await benchfill(repo, [collector], rules.prefilter)
    assert _benchmarks(repo) == [{4: Benchmark(3.0, 30.0, 10)}]
    asked = [c[1] for c in collector.calls if c[0] == "fetch_klines_15m"]
    assert {a[0] for a in asked} == {*members, "BTCUSDT"}  # type: ignore[index]
    assert {a[1] for a in asked} == {T0}  # type: ignore[index]


async def test_unavailable_klines_leave_it_empty(repo: SqueezeRepo, rules: SqueezeRules) -> None:
    """末根 K 线取不到就留空，不拿前面的凑，更不写 0。"""
    _outcome(repo)
    collector = _collector()
    collector.klines = {k: v[:-20] for k, v in collector.klines.items()}
    report = await benchfill(repo, [collector], rules.prefilter)
    assert report == FillReport(gaps=2, completed=1, empty=1)
    (found,) = _benchmarks(repo)
    assert found[24] == Benchmark()


async def test_new_listing_without_a_price_then_is_skipped(
    repo: SqueezeRepo, rules: SqueezeRules
) -> None:
    _outcome(repo, windows=(4,))
    collector = _collector()
    late = tuple(k for k in collector.klines["M1USDT"] if k.open_ms > T0)
    young = tuple(k for k in collector.klines["M2USDT"] if k.open_ms >= T0 - 8 * M15)
    collector.klines = {**collector.klines, "M1USDT": late, "M2USDT": young}
    await benchfill(repo, [collector], rules.prefilter)
    (found,) = _benchmarks(repo)
    assert found[4].peers_n == 11  # 触发时还没上市的 M1 不算；上市两小时的 M2 算


@dataclass
class _Flaky(FakeCollector):
    """前 `outage` 次 K 线请求失败。"""

    outage: int = 0

    async def fetch_klines_15m(self, inst_id: str, start_ms: int, end_ms: int) -> list[Kline]:
        if self.outage > 0:
            self.outage -= 1
            raise RuntimeError("网络断开")
        return await super().fetch_klines_15m(inst_id, start_ms, end_ms)


def _flaky(outage: int) -> _Flaky:
    base = _collector()
    return _Flaky(name=base.name, universe=base.universe, klines=base.klines, outage=outage)


async def test_short_outage_is_waited_out(repo: SqueezeRepo, rules: SqueezeRules) -> None:
    _outcome(repo)
    naps = _Naps()
    report = await benchfill(repo, [_flaky(7)], rules.prefilter, sleep=naps)
    assert report == FillReport(gaps=2, completed=2)
    assert naps.taken == [30.0, 30.0]  # 连断 5 次歇一次，回来又断 2 个，再歇一次补上


async def test_long_outage_writes_nothing(
    repo: SqueezeRepo, rules: SqueezeRules, caplog: pytest.LogCaptureFixture
) -> None:
    _outcome(repo)
    _outcome(repo, "okx")
    okx = _collector(name="okx")
    report = await benchfill(repo, [_flaky(10**6), okx], rules.prefilter, sleep=_Naps())
    assert report == FillReport(gaps=4, completed=2, failed_exchanges=("binance",))
    assert len(repo.archive.benchmark_gaps()) == 2  # 另一所照样补上了；这一所下次再来
    assert "benchfill_exchange_gave_up" in {r.getMessage() for r in caplog.records}


async def test_no_market_list_no_attempt(repo: SqueezeRepo, rules: SqueezeRules) -> None:
    _outcome(repo)
    broken = FakeCollector(name="binance", fail=frozenset({"fetch_universe"}))
    report = await benchfill(repo, [broken], rules.prefilter)
    assert report == FillReport(gaps=2, failed_exchanges=("binance",))


def test_batches_are_cut_by_span() -> None:
    def gap(at_ms: int) -> BenchmarkGap:
        return BenchmarkGap(1, "binance", at_ms, 4, Benchmark())

    gaps = [gap(T), gap(T + 3 * DAY_MS), gap(T + 3 * DAY_MS + 1), gap(T + 30 * DAY_MS)]
    assert [len(b.gaps) for b in plan_batches(gaps)] == [2, 1, 1]
    assert plan_batches([]) == ()


# ---------------------------------------------------------------- 命令行


def test_command_line(
    repo: SqueezeRepo,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _outcome(repo)
    url = f"sqlite:///{tmp_path / 'f.db'}"
    monkeypatch.setattr(mod, "build_gentle_collectors", lambda: (_collector(),))
    assert mod.main(["--db", url, "--dry-run"]) == 0
    assert capsys.readouterr().out == "缺基准的归因 2 条\n"
    monkeypatch.setenv("SQUEEZE_DB_URL", url)
    assert mod.main([]) == 0
    assert "补齐 2" in capsys.readouterr().out
    assert repo.archive.benchmark_gaps() == ()


def test_command_line_never_creates_or_upgrades_a_database(
    repo: SqueezeRepo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """升级库是服务启动时的事：旧服务还开着就被这条命令升了级，它重启时会打不开。"""
    monkeypatch.setattr(mod, "build_gentle_collectors", lambda: pytest.fail("不该联网"))
    missing, old = tmp_path / "typo.db", tmp_path / "f.db"
    with closing(sqlite3.connect(old)) as raw:
        raw.execute("PRAGMA user_version = 2")
    for extra in ([], ["--dry-run"]):
        assert mod.main(["--db", f"sqlite:///{missing}", *extra]) == 1
        assert not missing.exists()
        assert mod.main(["--db", f"sqlite:///{old}", *extra]) == 1
    with closing(sqlite3.connect(old)) as raw:
        assert raw.execute("PRAGMA user_version").fetchone() == (2,)


def test_command_line_reports_failure(
    repo: SqueezeRepo,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _outcome(repo)
    broken = FakeCollector(name="binance", fail=frozenset({"fetch_universe"}))
    monkeypatch.setattr(mod, "build_gentle_collectors", lambda: (broken,))
    assert mod.main(["--db", f"sqlite:///{tmp_path / 'f.db'}"]) == 1
    assert "重新执行" in capsys.readouterr().out
    assert mod.main(["--db", "not a url"]) == 1
    monkeypatch.setenv("SQUEEZE_RULES_PATH", str(tmp_path / "missing.json"))
    assert mod.main(["--dry-run"]) == 2


def test_requests_are_slower_than_the_service(monkeypatch: pytest.MonkeyPatch) -> None:
    normal = CollectorSettings()
    seen: list[CollectorSettings] = []

    def build(settings: CollectorSettings, clock: object) -> FakeCollector:
        seen.append(settings)
        return FakeCollector(name="binance")

    for name in ("build_binance_collector", "build_okx_collector"):
        monkeypatch.setattr(f"squeeze.collectors.{name}", build)
    mod.build_gentle_collectors()
    assert len(seen) == 2
    for s in seen:
        assert s.binance_weight_per_s <= normal.binance_weight_per_s / 4
        assert s.okx_public_rps < normal.okx_public_rps / 2
