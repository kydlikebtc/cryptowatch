"""结构口径对照：封条拒收、精简回放与完整回放一致、两段各算各的、同一份输入输出不变、命令行退出码。"""

from __future__ import annotations

import json
import logging
import multiprocessing
import sqlite3
from collections.abc import Callable, Iterator
from concurrent.futures import ProcessPoolExecutor
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from common.clock import FixedClock
from market.p4._exchange_io import ExchangeFileError, load_export
from market.p4._longframes import Freshness, LongFrames, build_series, keep_windows
from market.p4._replay_rows import steps
from market.rules.p2 import load_sentinel_rules, load_structure_rules
from market.rules.structure_model import StructureRules
from market.runtime import _structure_sections as sections
from market.runtime import structure_compare as command
from market.runtime._structure_replay import RULES_KEPT, lean_calcs, lean_cfg, replay_facts
from market.runtime._structure_report import Row, Section, payload, render, switch_rows
from market.runtime._structure_sections import CompareError, Setup, compare_dev, compare_recent
from market.runtime._structure_stats import WINDOW_H
from market.runtime._structure_variants import DRIFT_TIERS, GAP_TIERS, SWITCHES, variants
from market.runtime.p2.calcs import default_calcs
from market.runtime.p2.runner import Runner, step_times
from market.runtime.tuning import Tuning
from market.storage.migrate import SCHEMA_VERSION
from market.storage.repo import open_repo
from quant.evidence import load_evidence
from quant.exchange import MANIFEST_FILE
from quant.outcomes import load_outcome_rules
from quant.series import DAY_MS, HOUR_MS, MINUTE_MS

from .helpers import SYMBOL
from .long_world import World, WorldStore, build_world, write_export

REGISTERED_END = load_evidence().dev_end_ms
Raw = dict[str, Any]


@pytest.fixture(scope="module")
def setup() -> Setup:
    return Setup(
        load_structure_rules(), load_sentinel_rules(), load_outcome_rules(), SYMBOL, Tuning()
    )  # fmt: skip


@pytest.fixture(scope="module")
def world() -> World:
    return build_world()


@pytest.fixture(scope="module")
def export(world: World, tmp_path_factory: pytest.TempPathFactory) -> Path:
    directory = tmp_path_factory.mktemp("compare") / "bars"
    write_export(directory, world, dev_end_ms=world.end_ms)
    return directory


@pytest.fixture(scope="module")
def dev(export: Path, setup: Setup, world: World) -> Section:
    return compare_dev(export, setup, 1, dev_end_ms=world.end_ms)


@pytest.fixture(scope="module")
def recent(setup: Setup, world: World) -> Section:
    return compare_recent(WorldStore(world), setup, world.end_ms + 1)  # type: ignore[arg-type]


# ---------------------------------------------------------------- 档位
def _changed(base: StructureRules, other: StructureRules) -> set[str]:
    """两份规则里取值不同的键（点分路径）。"""

    def flat(value: Any, path: str = "") -> Iterator[tuple[str, Any]]:
        if isinstance(value, dict):
            for key, item in value.items():
                yield from flat(item, f"{path}.{key}" if path else str(key))
        else:
            yield path, value

    left, right = dict(flat(base.model_dump())), dict(flat(other.model_dump()))
    return {key for key in left | right if left.get(key) != right.get(key)}


def test_each_tier_moves_exactly_one_switch_and_the_version(setup: Setup) -> None:
    current, *rest = setup.variants
    assert (current.switch, current.label) == (None, "现状")
    assert current.rules == setup.structure
    assert len(rest) == 2 + len(DRIFT_TIERS) + len(GAP_TIERS)
    paths = {
        "track_with_new_box": {"breakout.track_with_new_box"},
        "count_from_next_bar": {"breakout.count_from_next_bar"},
        "max_drift_ratio": {f"range.timeframes.{tf}.max_drift_ratio" for tf in ("4h", "1h")},
        "min_gap_bars": {"divergence.min_gap_bars"},
    }
    for variant in rest:
        assert variant.switch is not None
        assert _changed(current.rules, variant.rules) == paths[variant.switch] | {"rule_version"}
    versions = [v.rules.rule_version for v in setup.variants]
    assert len(set(versions)) == len(versions)


def test_switches_already_on_do_not_leak_into_the_current_row(setup: Setup) -> None:
    raw: Raw = setup.structure.model_dump()
    raw["breakout"]["track_with_new_box"] = True
    raw["divergence"]["min_gap_bars"] = 4
    tuned = StructureRules.model_validate(raw)
    assert tuned.rule_version != setup.structure.rule_version
    assert variants(tuned) == variants(setup.structure)


# ---------------------------------------------------------------- 回放
def test_the_lean_replay_sees_what_the_full_one_sees(
    export: Path, setup: Setup, world: World
) -> None:
    """裁掉的部分不影响结果：六条规则的事件与完整回放逐条相同，箱体与破位也一样。"""
    rules, cfg = setup.structure, setup.sentinels
    series = build_series(load_export(export, lambda entry: True), rules)
    times = step_times(world.first_ms, world.end_ms, HOUR_MS)

    def frames() -> LongFrames:
        windows = keep_windows(rules, cfg, setup.tuning)
        return LongFrames(series, rules, Freshness.of(setup.tuning), windows)

    full, boxes = [], set()
    for _, result in steps(Runner(default_calcs(), rules, cfg, SYMBOL), frames(), times):
        full += [e for e in result.events if e.rule_id in RULES_KEPT]
        boxes |= {
            (box.range.timeframe, box.range.active.start_ms)
            for box in (result.states.box_4h, result.states.box_1h)
            if box.range.active is not None
        }
    lean = replay_facts(
        lean_calcs(default_calcs(), rules), rules, lean_cfg(cfg), SYMBOL, frames(), times
    )
    assert len(full) > 50
    assert [(e.rule_id, e.dir, e.ts_ms, e.price, e.dedup_key) for e in full] == [
        (e.rule_id, e.dir, e.ts_ms, e.price, e.dedup_key) for e in lean.events
    ]
    assert sum(lean.boxes.values()) == len(boxes)
    assert lean.steps == len(times)


def test_steps_longer_than_an_hour_are_refused(setup: Setup, world: World) -> None:
    calcs = lean_calcs(default_calcs(), setup.structure)
    with pytest.raises(ValueError, match="1 小时"):
        replay_facts(
            calcs, setup.structure, lean_cfg(setup.sentinels), SYMBOL,
            WorldStore(world), range(0, 10, 2 * HOUR_MS),  # type: ignore[arg-type]
        )  # fmt: skip


# ---------------------------------------------------------------- 开发区
def test_every_switch_changes_something_and_gets_a_verdict(dev: Section) -> None:
    current = dev.rows[0].facts
    assert dev.kind == "dev"
    assert sum(current.boxes.values()) > 10
    assert current.tracks
    assert current.divergences
    (tracked,) = switch_rows(dev, "track_with_new_box")
    assert len(tracked.facts.tracks) == len(current.tracks)
    assert len(tracked.facts.events) >= len(current.events)
    gaps = [len(row.facts.divergences) for row in switch_rows(dev, "min_gap_bars")]
    assert gaps == sorted(gaps, reverse=True)
    assert gaps[-1] < len(current.divergences)
    assert [item.switch for item in dev.advice] == list(SWITCHES)
    assert all(item.keep for item in dev.advice)  # 三十天的样本撑不起任何改动


def test_no_sample_reaches_past_the_end_of_the_dev_region(dev: Section, world: World) -> None:
    last_ms = world.end_ms - WINDOW_H * HOUR_MS
    for row in dev.rows:
        for rule_id, perf in row.perfs.items():
            usable = [
                e for e in row.facts.events
                if e.rule_id == rule_id and e.dir != 0 and e.ts_ms <= last_ms
            ]  # fmt: skip
            assert perf.n <= len(usable)
            assert perf.events == sum(e.rule_id == rule_id for e in row.facts.events)


@pytest.mark.parametrize(
    ("until_h", "marked_h", "registered_h", "told"),
    [
        (0, None, 0, "没有登记开发区终点"),
        (0, 0, -1, "越过了登记的开发区终点"),
        (0, -1, 0, "越过了登记的开发区终点"),
        (-2, 0, -1, "越过了登记的开发区终点"),
    ],
    ids=["没有标记", "内容晚于登记", "清单自己说越界", "标记晚于登记"],
)
def test_an_export_that_may_hold_sealed_data_is_refused_unread(
    setup: Setup, world: World, tmp_path: Path, until_h: int, marked_h: int | None,
    registered_h: int, told: str,
) -> None:  # fmt: skip
    """封条先于读取：序列文件删光了，报的仍是封条的错，说明一个都没打开。"""
    end_ms = world.end_ms
    write_export(
        tmp_path, world.cut(world.first_ms + 2 * DAY_MS), until_ms=end_ms + until_h * HOUR_MS,
        dev_end_ms=None if marked_h is None else end_ms + marked_h * HOUR_MS,
    )  # fmt: skip
    for path in tmp_path.glob("*.jsonl"):
        path.unlink()
    with pytest.raises(CompareError, match=told):
        compare_dev(tmp_path, setup, 1, dev_end_ms=end_ms + registered_h * HOUR_MS)


def test_an_export_of_another_symbol_or_with_missing_files_is_refused(
    setup: Setup, export: Path, world: World, tmp_path: Path
) -> None:
    with pytest.raises(CompareError, match="当前标的是 ETH"):
        compare_dev(export, replace(setup, symbol="ETH"), 1, dev_end_ms=world.end_ms)
    write_export(tmp_path, world.cut(world.first_ms + DAY_MS), dev_end_ms=world.end_ms)
    (tmp_path / "bars.binance.perp.15m.jsonl").unlink()
    with pytest.raises(ExchangeFileError):
        compare_dev(tmp_path, setup, 1, dev_end_ms=world.end_ms)


def _can_spawn() -> bool:
    try:
        ProcessPoolExecutor(1, mp_context=multiprocessing.get_context("spawn")).shutdown()
    except OSError:
        return False
    return True


@pytest.mark.skipif(not _can_spawn(), reason="这个环境不许建进程间信号量（沙箱）")
def test_the_number_of_processes_does_not_change_the_result(
    setup: Setup, world: World, tmp_path: Path
) -> None:
    short = world.cut(world.first_ms + 8 * DAY_MS)
    write_export(tmp_path, short, dev_end_ms=short.end_ms)
    one, two = (
        compare_dev(tmp_path, setup, jobs, dev_end_ms=short.end_ms) for jobs in (1, 2)
    )  # fmt: skip
    assert render((one,), setup.versions) == render((two,), setup.versions)


def test_no_pool_is_explained_with_the_way_out(
    setup: Setup, export: Path, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*_args: object, **_kwargs: object) -> None:
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(sections, "ProcessPoolExecutor", refuse)
    with pytest.raises(CompareError, match="--jobs 1"):
        compare_dev(export, setup, 2, dev_end_ms=world.end_ms)


# ---------------------------------------------------------------- 近期数据
def test_recent_data_is_listed_but_never_judged(recent: Section, setup: Setup) -> None:
    assert (recent.kind, recent.data_hash, recent.advice) == ("recent", None, ())
    assert len(recent.rows) == len(setup.variants)
    gaps = [gap for row in recent.rows for gap in row.gaps.values()]
    assert gaps
    assert all((gap.t, gap.p, gap.q) == (None, None, None) for gap in gaps)


def _tracks(row: Row) -> list[tuple[object, ...]]:
    """破位跟踪，量能倍数取到 9 位：两条路求和的次序不同，末位会差一点。"""
    return [
        (replace(t, vol_rel=None), None if t.vol_rel is None else round(t.vol_rel, 9))
        for t in row.facts.tracks
    ]


def test_the_same_history_reads_the_same_from_either_source(dev: Section, recent: Section) -> None:
    """两段走同一套回放：同一段行情，从导出读与从行情库读，结构计数与事件逐条相同。"""
    for one, other in zip(dev.rows, recent.rows, strict=True):
        assert one.facts.boxes == other.facts.boxes, one.variant.label
        assert _tracks(one) == _tracks(other)
        assert one.facts.phases == other.facts.phases
        assert one.facts.events == other.facts.events
        assert one.perfs == other.perfs


def test_an_empty_store_says_the_section_cannot_be_made(setup: Setup, world: World) -> None:
    empty = WorldStore(World({}, {}, ()))
    with pytest.raises(CompareError, match="没有主序列"):
        compare_recent(empty, setup, world.end_ms)  # type: ignore[arg-type]


# ---------------------------------------------------------------- 报告
def test_the_report_keeps_the_sections_apart_and_says_what_is_thin(
    dev: Section, recent: Section, setup: Setup
) -> None:
    text = render((dev, recent), setup.versions)
    first, second = text.index("## 开发区"), text.index("## 本机近期数据")
    assert first < text.index("### 推荐值") < second
    assert "### 推荐值" not in text[second:]
    assert "不检验，也不参与推荐值的判断" in text[second:]
    assert "样本不足" in text
    assert "没有足够证据改变现状" in text
    assert text.count("| 现状 |") == 2 * (3 + len(RULES_KEPT))
    assert render((dev, recent), setup.versions) == text


def test_the_payload_holds_every_cell(dev: Section, setup: Setup) -> None:
    body = payload((dev,), setup.versions)
    json.dumps(body, allow_nan=False)
    (section,) = body["sections"]
    assert section["steps"] == dev.rows[0].facts.steps
    assert [row["rule_version"] for row in section["rows"]] == [
        v.rules.rule_version for v in setup.variants
    ]
    for row in section["rows"][1:]:
        assert set(row["vs_current"]) == set(row["perf"]) == set(RULES_KEPT)
    assert {item["switch"] for item in section["advice"]} == set(SWITCHES)


# ---------------------------------------------------------------- 命令行
Run = Callable[..., int]


@pytest.fixture(scope="module")
def sealed_world() -> World:
    """一小段恰好止于登记终点的虚构行情，命令行才肯收。"""
    return build_world(days=4, start_ms=REGISTERED_END - 4 * DAY_MS)


@pytest.fixture
def db(clean_env: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    clean_env.setenv("RELAY_INGEST_SECRET", "compare-test")
    clean_env.setenv("MARKET_DB_URL", f"sqlite:///{tmp_path / 'market.db'}")
    return tmp_path / "market.db"


def _fill(path: Path, world: World) -> None:
    repo = open_repo(f"sqlite:///{path}")
    for bars in world.minutes.values():
        repo.upsert_bars_1m(bars)
    repo.close()


def _dump(path: Path) -> list[str]:
    """库里的全部内容。"""
    with closing(sqlite3.connect(path)) as conn:
        return list(conn.iterdump())


def test_the_command_prints_both_sections_and_writes_nothing_to_the_store(
    db: Path, sealed_world: World, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _fill(db, sealed_world)
    before = _dump(db)
    write_export(tmp_path / "bars", sealed_world, dev_end_ms=REGISTERED_END)
    out = tmp_path / "deep" / "compare.json"
    argv = ["--bars", str(tmp_path / "bars"), "--jobs", "1", "--out", str(out)]
    clock = FixedClock(REGISTERED_END + MINUTE_MS)
    assert command.main(argv, clock=clock) == command.EXIT_OK
    text = capsys.readouterr().out
    assert text.index("## 开发区") < text.index("## 本机近期数据")
    assert str(tmp_path) not in text
    saved = out.read_text(encoding="utf-8")
    assert [s["kind"] for s in json.loads(saved)["sections"]] == ["dev", "recent"]
    assert str(tmp_path) not in saved
    assert _dump(db) == before
    assert command.main(argv, clock=clock) == command.EXIT_OK
    assert capsys.readouterr().out == text
    assert out.read_text(encoding="utf-8") == saved


def test_the_replay_is_quiet_and_log_levels_are_put_back(
    db: Path, sealed_world: World, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """两节都不打逐根 K 线的日志；压低的级别是整个进程共用的，成功、失败都要还原。"""
    names = ("market.calc", "market.sentinel", "market.runtime.p2", "sentinelkit")
    before = [logging.getLogger(name).level for name in names]
    _fill(db, sealed_world)
    write_export(tmp_path / "bars", sealed_world, dev_end_ms=REGISTERED_END)
    argv = ["--bars", str(tmp_path / "bars"), "--jobs", "1"]
    capsys.readouterr()
    assert command.main(argv, clock=FixedClock(REGISTERED_END + MINUTE_MS)) == command.EXIT_OK
    logged = capsys.readouterr().err
    assert logged.count("structure_variant_replayed") == 2 * 13  # 每节每档一行，进度看得见
    assert not any(event in logged for event in ("range_formed", "divergence_detected"))
    assert "p2_sentinel_round" not in logged
    assert [logging.getLogger(name).level for name in names] == before

    def fail_inside() -> None:
        with sections.quiet_logs():
            assert logging.getLogger("market.calc").level == logging.WARNING
            raise RuntimeError

    with pytest.raises(RuntimeError):
        fail_inside()
    assert [logging.getLogger(name).level for name in names] == before


def test_the_command_can_list_either_section_alone(
    db: Path, sealed_world: World, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_export(tmp_path / "bars", sealed_world, dev_end_ms=REGISTERED_END)
    argv = ["--bars", str(tmp_path / "bars"), "--jobs", "1", "--no-recent"]
    assert command.main(argv) == command.EXIT_OK
    assert "## 本机近期数据" not in capsys.readouterr().out
    assert not db.exists()
    _fill(db, sealed_world)
    assert command.main([], clock=FixedClock(REGISTERED_END + MINUTE_MS)) == command.EXIT_OK
    text = capsys.readouterr().out
    assert "## 开发区" not in text
    assert "### 推荐值" not in text


def test_a_missing_store_is_reported_not_created(
    db: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert command.main([]) == command.EXIT_FAILED
    assert not db.exists()
    assert capsys.readouterr().out == ""


def test_an_older_store_is_left_as_it_was(
    db: Path, sealed_world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    """表结构落后的库不由这条命令升级：说清楚该怎么办，文件一个字节都不动。"""
    _fill(db, sealed_world)
    with closing(sqlite3.connect(db)) as conn:
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION - 1}")
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    before = db.read_bytes()
    assert command.main([]) == command.EXIT_FAILED
    said = capsys.readouterr()
    assert said.out == ""
    assert "请先启动一次新版行情服务" in said.err
    assert db.read_bytes() == before


def test_a_file_that_is_not_a_store_is_reported(
    db: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db.write_bytes(b"not a database" * 100)
    assert command.main([]) == command.EXIT_FAILED
    assert "行情库读不了" in capsys.readouterr().err


def test_an_export_past_the_registered_end_is_refused(
    db: Path, export: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """登记的终点取自随包发布的证据文件，清单自己写什么都不算数。"""
    assert (export / MANIFEST_FILE).is_file()
    argv = ["--bars", str(export), "--jobs", "1", "--no-recent"]
    assert command.main(argv) == command.EXIT_FAILED
    assert capsys.readouterr().out == ""


def test_bad_configuration_and_bad_arguments(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("MARKET_DB_URL", "sqlite:///:memory:")
    assert command.main([]) == command.EXIT_CONFIG  # 没有签名密钥
    for argv in (["--no-recent"], ["--jobs", "0"], ["--jobs", "99"], ["--nope"]):
        with pytest.raises(SystemExit) as caught:
            command.main(argv)
        assert caught.value.code == command.EXIT_CONFIG
