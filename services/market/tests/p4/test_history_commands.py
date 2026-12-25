"""`outcomes-import` 与 `rescore`：口径与线上一致、整份替换、对不上就不动库、绝不碰线上记录。"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

import pytest
from sqlalchemy.exc import OperationalError

from common.clock import FixedClock
from market.p4 import cli, store_outcomes
from market.p4._exchange_io import ExchangeFileError, write_lines, write_text
from market.p4._outcomes_import import ReplayImport, import_outcomes
from market.p4.outcomes_replay import ReplayBaseline, load_replay_baseline
from market.p4.storage import P4Store, open_p4_store
from market.storage import StorageError
from market.storage.repo import open_repo
from quant.evidence import load_evidence
from quant.exchange import (
    EVENTS_FILE,
    EXCHANGE_FORMAT,
    MANIFEST_FILE,
    METRICS_FILE,
    PIVOTS_FILE,
    SUMMARY_FILE,
    Manifest,
    ProductFile,
    ReplaySummary,
    data_hash,
    dump_manifest,
    dump_note,
    encode_event,
)
from quant.labels import Label, forward_label
from quant.outcomes import OutcomeEvent, load_outcome_rules
from quant.series import DAY_MS, HOUR_MS, Bar, official_grid

from .helpers import SYMBOL, T0
from .long_world import World, build_world, write_export
from .scorer_rig import TRAINED, bullish, logged, put_panel, trained_rules, write_rules

RULES = load_outcome_rules()
NOW = T0 + 30 * DAY_MS
LABEL_SERIES = ("binance", "perp", "15m")
REGISTERED_END = load_evidence().dev_end_ms
"""随包登记的开发区终点，命令行只认它。虚构行情多半在 2026 年 12 月，直接调函数的测试另传一个。"""


@pytest.fixture(scope="module")
def world() -> World:
    return build_world(days=6)


@pytest.fixture(scope="module")
def sealed_world() -> World:
    """同样是虚构行情，但整段早于登记的终点，命令行才肯收。"""
    return build_world(days=6, start_ms=REGISTERED_END // DAY_MS * DAY_MS - 6 * DAY_MS)


@pytest.fixture
def db(clean_env: pytest.MonkeyPatch, tmp_path: Path) -> str:
    url = f"sqlite:///{tmp_path / 'market.db'}"
    clean_env.setenv("RELAY_INGEST_SECRET", "history-commands-test")
    clean_env.setenv("MARKET_DB_URL", url)
    return url


def event(index: int, ts_ms: int, **changes: object) -> OutcomeEvent:
    base = OutcomeEvent(f"e{index}", "breakout", "v1", "structure", 1, "warn", ts_ms, 100.0,
                        "replay")  # fmt: skip
    return replace(base, **changes)  # type: ignore[arg-type]


def products(
    folder: Path, events: Sequence[OutcomeEvent], digest: str, *, symbol: str = SYMBOL,
    dev_end_ms: int | None = NOW, to_ms: int = 1,
) -> Path:  # fmt: skip
    """写成长回放产物的样子，返回事件文件的路径。`dev_end_ms=None` 是没有开发区标记的旧产物。"""
    folder.mkdir()
    rows, checksum = write_lines(folder / EVENTS_FILE, [encode_event(item) for item in events])
    empty = ProductFile(rows=0, checksum="x")
    files = {EVENTS_FILE: ProductFile(rows=rows, checksum=checksum), METRICS_FILE: empty,
             PIVOTS_FILE: empty}  # fmt: skip
    summary = ReplaySummary(
        format=EXCHANGE_FORMAT, symbol=symbol, data_hash=digest, from_ms=0, to_ms=to_ms,
        step_min=15, steps=1, rule_versions={"sentinels": "v1"}, skipped_rules=(),
        partly_skipped_rules=(), limits=(), events={}, pivots={}, metrics={}, files=files,
        dev_end_ms=dev_end_ms, past_dev_end=None if dev_end_ms is None else to_ms > dev_end_ms,
    )  # fmt: skip
    write_text(folder / SUMMARY_FILE, dump_note(summary))
    return folder / EVENTS_FILE


def quarters(world: World) -> list[Bar]:
    """与导出目录里相同的 15m 条，由 1m 条另算一遍。"""
    rows = world.minutes["binance", "perp"]
    chunks = [rows[i : i + 15] for i in range(0, len(rows), 15)]
    return [
        Bar(c[0].open_ms, c[0].open_ms + 15 * 60_000, c[0].open, max(b.high for b in c),
            min(b.low for b in c), c[-1].close, 1.0, None, None, 1.0)
        for c in chunks
    ]  # fmt: skip


def export_of(world: World, tmp_path: Path) -> Manifest:
    """写一份合规的导出，返回清单。"""
    return write_export(tmp_path / "bars", world, dev_end_ms=NOW)


def run_import(store: P4Store, path: Path, bars: Path, *, registered_ms: int = NOW) -> ReplayImport:
    return import_outcomes(store, RULES, path, bars, now_ms=NOW, dev_end_ms=registered_ms)


# ---------------------------------------------------------------- outcomes-import
def test_import_matches_an_independent_computation(
    world: World, store: P4Store, tmp_path: Path
) -> None:
    manifest = export_of(world, tmp_path)
    start = world.first_ms + DAY_MS
    events = [event(i, start + i * 7 * HOUR_MS + 60_000, price=90_000.0 + i) for i in range(6)]
    path = products(tmp_path / "out", events, manifest.data_hash)
    report = run_import(store, path, tmp_path / "bars")

    bars = quarters(world)
    stored_events, outcomes = store.replay_outcomes()
    assert stored_events == tuple(events)
    assert report.rows == len(outcomes) == 6 * len(RULES.windows_h)
    by_id = {item.event_id: item for item in events}
    for item in outcomes:
        origin = by_id[item.event_id]
        label = forward_label(bars, origin.ts_ms, item.window_h, min_coverage=0.9,
                              entry_px=origin.price)  # fmt: skip
        assert isinstance(label, Label)
        assert (item.ret_pct, item.mfe_pct, item.mae_pct) == pytest.approx(
            (label.ret_pct, label.mfe_pct, label.mae_pct)
        )
        assert item.filled_ms == manifest.to_ms


def test_unfinished_windows_and_excluded_or_priceless_events_are_left_out(
    world: World, store: P4Store, tmp_path: Path
) -> None:
    manifest = export_of(world, tmp_path)
    late, early = world.end_ms - 5 * HOUR_MS, world.first_ms + DAY_MS
    events = [
        event(1, late), event(2, early, cat="system"), event(3, early, price=None),
        event(4, early),
    ]  # fmt: skip
    path = products(tmp_path / "out", events, manifest.data_hash)
    report = run_import(store, path, tmp_path / "bars")
    got = {(item.event_id, item.window_h) for item in store.replay_outcomes()[1]}
    assert got == {("e1", 1), ("e1", 4), *(("e4", h) for h in RULES.windows_h)}
    assert report.excluded == 1
    assert report.skipped == {"not_due": 2, "no_price": 4}


def test_a_second_import_replaces_the_first_and_is_repeatable(
    world: World, store: P4Store, tmp_path: Path
) -> None:
    manifest = export_of(world, tmp_path)
    start = world.first_ms + DAY_MS
    old = products(tmp_path / "old", [event(9, start, rule_version="v0")], manifest.data_hash)
    new = products(tmp_path / "new", [event(1, start)], manifest.data_hash)
    run_import(store, old, tmp_path / "bars")
    first = run_import(store, new, tmp_path / "bars")
    once = store.replay_outcomes()
    assert first.replaced == len(RULES.windows_h)
    assert {item.event_id for item in once[0]} == {"e1"}
    run_import(store, new, tmp_path / "bars")
    assert store.replay_outcomes() == once


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"data_hash": "other"}, "不是同一份导出"),
        ({"symbol": "ETH"}, "ETH"),
        ({"source": "live"}, "线上事件"),
        ({"summary": False}, "汇总"),
        ({"broken_summary": True}, SUMMARY_FILE),
        ({"rename": "mine.jsonl"}, "不是长回放的产物"),
        ({"cat": "system"}, "没有一个窗口能回填"),
    ],
)
def test_mismatched_inputs_are_refused_before_touching_the_database(
    changes: dict[str, object], expected: str, sealed_world: World, db: str, tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    manifest = write_export(tmp_path / "bars", sealed_world, dev_end_ms=REGISTERED_END)
    start = sealed_world.first_ms + DAY_MS
    kept = {key: changes[key] for key in ("source", "cat") if key in changes}
    path = products(
        tmp_path / "out", [event(1, start, **kept)],
        str(changes.get("data_hash", manifest.data_hash)),
        symbol=str(changes.get("symbol", SYMBOL)), dev_end_ms=REGISTERED_END,
    )  # fmt: skip
    if changes.get("summary") is False:
        path.with_name(SUMMARY_FILE).unlink()
    if changes.get("broken_summary"):
        path.with_name(SUMMARY_FILE).write_text("{}", encoding="utf-8")
    if "rename" in changes:
        path = path.rename(path.with_name(str(changes["rename"])))
    argv = ["outcomes-import", "--events", str(path), "--bars", str(tmp_path / "bars")]
    assert cli.main(argv, clock=FixedClock(NOW)) == 1
    assert expected in str(logged(caplog, "command_failed")["error"])


def test_an_export_without_the_label_series_is_refused(
    world: World, store: P4Store, tmp_path: Path
) -> None:
    manifest = export_of(world, tmp_path)
    kept = tuple(s for s in manifest.series if (s.venue, s.market, s.tf) != LABEL_SERIES)
    cut = manifest.model_copy(update={"series": kept, "data_hash": data_hash(kept)})
    (tmp_path / "bars" / MANIFEST_FILE).write_text(dump_manifest(cut), encoding="utf-8")
    path = products(tmp_path / "out", [event(1, world.first_ms + DAY_MS)], cut.data_hash)
    with pytest.raises(ExchangeFileError, match=r"binance\.perp\.15m"):
        run_import(store, path, tmp_path / "bars")


def test_import_command_runs_end_to_end_on_real_replay_products(
    sealed_world: World, db: str, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    write_export(tmp_path / "bars", sealed_world, dev_end_ms=REGISTERED_END)
    bars = ["--bars", str(tmp_path / "bars")]
    assert cli.main(["long-replay", *bars, "--out", str(tmp_path / "out")]) == 0
    argv = ["outcomes-import", "--events", str(tmp_path / "out" / EVENTS_FILE), *bars]
    assert cli.main(argv, clock=FixedClock(NOW)) == 0
    report = logged(caplog, "replay_outcomes_imported")
    assert report["events"] > 0
    assert report["rows"] > 0
    assert report["dev_end_ms"] == REGISTERED_END
    assert report["baseline_n"]["1h"] > 0


# ---------------------------------------------------------------- 留出集的封条
def stored_baseline(store: P4Store) -> ReplayBaseline | None:
    return load_replay_baseline(store, store.replay_outcomes()[1], RULES)


DEV_END = 1_753_963_200_000
"""登记过的开发区终点：2025-07-31 12:00 UTC。"""


def imported(world: World, store: P4Store, tmp_path: Path) -> tuple[Path, str]:
    """先导入一批合规的样本，返回导出目录与它的指纹。"""
    manifest = export_of(world, tmp_path)
    path = products(tmp_path / "good", [event(1, world.first_ms + DAY_MS)], manifest.data_hash)
    run_import(store, path, tmp_path / "bars")
    return tmp_path / "bars", manifest.data_hash


@pytest.mark.parametrize(
    ("dev_end_ms", "to_ms", "event_ms", "expected"),
    [
        pytest.param(None, 1, DEV_END - DAY_MS, "没有登记开发区终点", id="没有标记的旧文件"),
        pytest.param(DEV_END, DEV_END + 1, DEV_END - DAY_MS, "2025-07-31 12:00 UTC", id="回放越界"),
        pytest.param(DEV_END, DEV_END, DEV_END + 1, "其后的事件 1 条", id="有一条事件越界"),
    ],
)
def test_products_reaching_into_the_holdout_are_refused_and_old_samples_stay(
    dev_end_ms: int | None, to_ms: int, event_ms: int, expected: str,
    world: World, store: P4Store, tmp_path: Path,
) -> None:  # fmt: skip
    bars, digest = imported(world, store, tmp_path)
    before = store.replay_outcomes(), stored_baseline(store)
    assert before[1] is not None
    early = event(8, DEV_END - 30 * DAY_MS)  # 混着合规的事件也不行：整份拒收，不挑着收
    path = products(tmp_path / "bad", [early, event(9, event_ms)], digest,
                    dev_end_ms=dev_end_ms, to_ms=to_ms)  # fmt: skip
    with pytest.raises(ExchangeFileError, match=expected):
        run_import(store, path, bars)
    assert (store.replay_outcomes(), stored_baseline(store)) == before


def _refuse_and_keep(
    store: P4Store, path: Path, bars: Path, expected: str, registered_ms: int
) -> None:
    """拒收，而且旧样本与旧基准一行不变。"""
    before = store.replay_outcomes(), stored_baseline(store)
    assert before[1] is not None
    with pytest.raises(ExchangeFileError, match=expected):
        run_import(store, path, bars, registered_ms=registered_ms)
    assert (store.replay_outcomes(), stored_baseline(store)) == before


@pytest.mark.parametrize("event_h", [-1, 1], ids=["事件都在登记的终点之前", "有事件在它之后"])
def test_products_claiming_a_later_dev_end_than_registered_are_refused(
    event_h: int, world: World, store: P4Store, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """文件自称的终点不算数：按它自己的说法一条都没越界，也照样整份拒收。"""
    bars, digest = imported(world, store, tmp_path)
    registered_ms = world.first_ms + 2 * DAY_MS
    claimed_ms = registered_ms + DAY_MS
    late = event(9, registered_ms + event_h * HOUR_MS)
    path = products(tmp_path / "bad", [event(8, world.first_ms + DAY_MS), late], digest,
                    dev_end_ms=claimed_ms, to_ms=claimed_ms)  # fmt: skip
    _refuse_and_keep(store, path, bars, "越过了登记的开发区终点", registered_ms)
    refused = logged(caplog, "holdout_seal_refused")
    assert (refused["claimed_ms"], refused["dev_end_ms"]) == (claimed_ms, registered_ms)


@pytest.mark.parametrize(
    ("until_h", "marked_h", "expected"),
    [
        (0, None, "没有登记开发区终点"),
        (1, 0, "越过了登记的开发区终点"),
        (0, 1, "越过了登记的开发区终点"),
        (1, 1, "越过了登记的开发区终点"),
    ],
    ids=["没有标记", "清单自己说越界", "自称终点更晚", "自称没越界其实越了"],
)
def test_bars_reaching_into_the_holdout_are_refused_unread(
    until_h: int, marked_h: int | None, expected: str, world: World, store: P4Store,
    tmp_path: Path,
) -> None:  # fmt: skip
    """汇总没有问题，K 线清单有问题：收益是拿 K 线算的，同样整份拒收，序列文件一个都不打开。"""
    imported(world, store, tmp_path)
    registered_ms = world.first_ms + 3 * DAY_MS
    bars, until_ms = tmp_path / "late", registered_ms + until_h * HOUR_MS
    manifest = write_export(
        bars, world.cut(until_ms), until_ms=until_ms,
        dev_end_ms=None if marked_h is None else registered_ms + marked_h * HOUR_MS,
    )  # fmt: skip
    for file in bars.glob("*.jsonl"):
        file.unlink()
    path = products(tmp_path / "new", [event(2, world.first_ms + DAY_MS)], manifest.data_hash,
                    dev_end_ms=registered_ms)  # fmt: skip
    _refuse_and_keep(store, path, bars, expected, registered_ms)


def test_a_manifest_that_hides_late_bars_is_refused(
    world: World, store: P4Store, tmp_path: Path
) -> None:
    """清单说自己止于登记的终点，序列里却有更晚的 K 线：以内容为准。"""
    imported(world, store, tmp_path)
    registered_ms = world.first_ms + 3 * DAY_MS
    bars = tmp_path / "late"
    honest = write_export(bars, world, dev_end_ms=world.end_ms)
    lying = honest.model_copy(update={"to_ms": registered_ms, "dev_end_ms": registered_ms})
    (bars / MANIFEST_FILE).write_text(dump_manifest(lying), encoding="utf-8")
    path = products(tmp_path / "new", [event(2, world.first_ms + DAY_MS)], lying.data_hash,
                    dev_end_ms=registered_ms)  # fmt: skip
    _refuse_and_keep(store, path, bars, "K 线到", registered_ms)


def test_an_export_ending_exactly_at_the_registered_dev_end_is_accepted(
    world: World, store: P4Store, tmp_path: Path
) -> None:
    """照说明导出时，最后一根 K 线恰好收在登记的终点上，事件也可能正好落在那一刻：都合规。"""
    registered_ms = world.first_ms + 3 * DAY_MS + 12 * HOUR_MS
    bars = tmp_path / "bars"
    manifest = write_export(bars, world.cut(registered_ms), until_ms=registered_ms,
                            dev_end_ms=registered_ms)  # fmt: skip
    (label,) = [s for s in manifest.series if (s.venue, s.market, s.tf) == LABEL_SERIES]
    assert (label.last_ms, manifest.to_ms) == (registered_ms - 15 * 60_000, registered_ms)
    events = [event(1, registered_ms - 8 * HOUR_MS), event(2, registered_ms)]
    path = products(tmp_path / "out", events, manifest.data_hash, dev_end_ms=registered_ms,
                    to_ms=registered_ms)  # fmt: skip
    run_import(store, path, bars, registered_ms=registered_ms)
    got = {(item.event_id, item.window_h) for item in store.replay_outcomes()[1]}
    assert got == {("e1", 1), ("e1", 4)}  # 第二条收下但没有一个窗口在终点之前走完


def test_the_command_goes_by_the_registered_dev_end(
    world: World, db: str, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """命令行没有放宽终点的口子：2026 年 12 月的数据自称合规，也收不进来。"""
    manifest = export_of(world, tmp_path)
    path = products(tmp_path / "out", [event(1, world.first_ms + DAY_MS)], manifest.data_hash)
    argv = ["outcomes-import", "--events", str(path), "--bars", str(tmp_path / "bars")]
    assert cli.main(argv, clock=FixedClock(NOW)) == 1
    assert "越过了登记的开发区终点 2025-07-31 12:00 UTC" in str(
        logged(caplog, "command_failed")["error"]
    )


@pytest.mark.parametrize(("over_ms", "hours"), [(0, {1, 4}), (1, {1})])
def test_only_windows_ending_by_the_dev_end_are_kept(
    over_ms: int, hours: set[int], world: World, store: P4Store, tmp_path: Path
) -> None:
    """触发 + 窗口恰好等于开发区终点的收下，晚一毫秒就不收：那段收益已经用到了留出集。"""
    manifest = export_of(world, tmp_path)
    ts_ms = world.first_ms + DAY_MS
    dev_end_ms = ts_ms + 4 * HOUR_MS - over_ms
    path = products(tmp_path / "out", [event(1, ts_ms)], manifest.data_hash, dev_end_ms=dev_end_ms)
    report = run_import(store, path, tmp_path / "bars")
    assert {item.window_h for item in store.replay_outcomes()[1]} == hours
    assert report.skipped == {"past_dev_end": len(RULES.windows_h) - len(hours)}


# ---------------------------------------------------------------- 回放样本自己的基准
def test_the_baseline_covers_every_official_slot_of_the_same_history(
    world: World, store: P4Store, tmp_path: Path
) -> None:
    manifest = export_of(world, tmp_path)
    start, dev_end_ms = world.first_ms + DAY_MS, world.end_ms - 7 * HOUR_MS
    events = [event(1, start + HOUR_MS), event(0, start)]
    path = products(tmp_path / "out", events, manifest.data_hash, dev_end_ms=dev_end_ms)
    run_import(store, path, tmp_path / "bars")
    found = stored_baseline(store)
    assert found is not None
    assert (found.from_ms, found.to_ms, found.data_hash) == (start, dev_end_ms, manifest.data_hash)
    bars = quarters(world)
    for window_h in RULES.windows_h:
        grid = official_grid(start - 1, dev_end_ms - window_h * HOUR_MS)
        labels = [forward_label(bars, ts, window_h, min_coverage=0.9) for ts in grid]
        returns = [label.ret_pct for label in labels if isinstance(label, Label)]
        assert len(returns) > 0
        sums = found.windows[window_h]
        assert (sums.n, sums.up) == (len(returns), sum(ret > 0 for ret in returns))
        assert (sums.ret, sums.abs_ret) == pytest.approx((sum(returns), sum(map(abs, returns))))


def test_a_failed_import_leaves_the_old_samples_with_their_old_baseline(
    world: World, store: P4Store, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """新基准已经写好、样本却没写成：旧样本找到的仍是旧基准，不会一新一旧。"""
    bars, digest = imported(world, store, tmp_path)
    before = store.replay_outcomes(), stored_baseline(store)
    path = products(tmp_path / "new", [event(2, world.first_ms + 2 * DAY_MS)], digest)

    def broken(*_: object) -> int:
        raise OperationalError("insert", {}, OSError("磁盘满了"))

    with monkeypatch.context() as patch:
        patch.setattr(store_outcomes, "upsert", broken)
        with pytest.raises(StorageError):
            run_import(store, path, bars)
    assert (store.replay_outcomes(), stored_baseline(store)) == before
    run_import(store, path, bars)
    after = stored_baseline(store)
    assert after is not None
    assert after.from_ms == world.first_ms + 2 * DAY_MS


# ---------------------------------------------------------------- rescore
def test_rescore_command_appends_replay_rows_only(
    db: str, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    folder = tmp_path / "rules"
    folder.mkdir()
    write_rules(folder, trained_rules())
    repo = open_repo(db)
    store = open_p4_store(repo, SYMBOL, T0)
    grid = official_grid(T0 - 1, T0 + 12 * HOUR_MS)
    for ts_ms in grid:
        put_panel(store, ts_ms, bullish())
    repo.close()
    argv = ["rescore", "--rules", str(folder / f"{TRAINED}.json"), "--from", "2026-12-17T23:59",
            "--to", "2026-12-18T12:00"]  # fmt: skip
    for expected in (len(grid), 0):
        assert cli.main(argv, clock=FixedClock(NOW)) == 0
        assert logged(caplog, "scores_replayed")["inserted"] == expected
    repo = open_repo(db)
    rows = open_p4_store(repo, SYMBOL, T0).scores(0, NOW)
    repo.close()
    assert {row.source for row in rows} == {"replay"}
    assert [row.ts_ms for row in rows] == list(grid)


@pytest.mark.parametrize("name", ["scorer_v9_9.json", "scorer_v9_0.txt"])
def test_an_unreadable_scorer_file_is_a_configuration_error(
    name: str, db: str, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    argv = ["rescore", "--rules", str(tmp_path / name), "--from", "2026-12-01",
            "--to", "2026-12-02"]  # fmt: skip
    assert cli.main(argv, clock=FixedClock(NOW)) == 2
    assert logged(caplog, "config_error")["command"] == "rescore"


def test_samples_are_not_replaced_when_their_baseline_cannot_be_saved(
    world: World, store: P4Store, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """先存基准、再换样本：基准存不下就什么都不换，库里不会出现没有基准的新样本。"""
    bars, digest = imported(world, store, tmp_path)
    before = store.replay_outcomes(), stored_baseline(store)
    path = products(tmp_path / "new", [event(2, world.first_ms + 2 * DAY_MS)], digest)

    def full(*_: object) -> None:
        raise StorageError("磁盘满了")

    with monkeypatch.context() as patch:
        patch.setattr(P4Store, "kv_set", full)
        with pytest.raises(StorageError):
            run_import(store, path, bars)
    assert (store.replay_outcomes(), stored_baseline(store)) == before
