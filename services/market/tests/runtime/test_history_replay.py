"""历史回放（规格第 6 节）的框架本身：确定性、绝不读未来、汇总、不写库、命令行。

用假计算器验证：它们只依赖传进来的数据与状态，所以这里测的是编排（取数切片、逐步推进、输出）。
"""

from __future__ import annotations

import argparse
import io
import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from market.domain import Venue
from market.rules.structure_model import StructureRules
from market.runtime import cli, cli_p2
from market.runtime.history_replay import (
    HistoryReplayError,
    ReplayWindow,
    run_history_replay,
    starved_rules,
)
from market.runtime.p2.states import META_KEY, load_states
from market.runtime.tuning import Tuning
from market.sentinel.registry import default_registry
from market.sentinel.types import EngineCfg
from market.storage import engine as engine_module
from market.storage.repo import MarketRepo, open_repo

from .conftest import RELAY, SECRET
from .p2_fakes import HOUR, MIN, T0, FakeCalcs, seed_bars

MINUTES = 2 * 1440
END = T0 + MINUTES * MIN
MID = T0 + 30 * HOUR
STEP = 15 * MIN
SPIKES = (*range(600, 660), *range(2760, 2820))


@pytest.fixture
def other() -> Iterator[MarketRepo]:
    store = open_repo("sqlite://")
    yield store
    store.close()


def replay(
    repo: MarketRepo, rules: StructureRules, cfg: EngineCfg, *, from_ms: int = T0,
    to_ms: int = END, fake: FakeCalcs | None = None,
) -> tuple[list[str], dict[str, Any]]:  # fmt: skip
    """回放一次，返回（除汇总外的各行原文, 汇总）。每次都用一组全新的假计算器。"""
    out = io.StringIO()
    calcs = (fake or FakeCalcs(rules)).calcs()
    window = ReplayWindow(from_ms, to_ms, 15)
    summary = run_history_replay(repo, calcs, rules, cfg, "BTC", window, Tuning(), out)
    lines = out.getvalue().splitlines()
    assert out.getvalue().endswith("\n")
    assert json.loads(lines[-1]) == summary
    return lines[:-1], summary


def ts_of(line: str) -> int:
    return int(json.loads(line)["ts_ms"])


def test_two_runs_over_the_same_data_are_byte_identical(
    repo: MarketRepo, structure_rules: StructureRules, sentinel_cfg: EngineCfg
) -> None:
    seed_bars(repo, MINUTES, spike_at=SPIKES)
    outputs = []
    for _ in range(2):
        out = io.StringIO()
        run_history_replay(
            repo, FakeCalcs(structure_rules).calcs(), structure_rules, sentinel_cfg, "BTC",
            ReplayWindow(T0, END, 15), Tuning(), out,
        )  # fmt: skip
        outputs.append(out.getvalue().encode())
    assert outputs[0] == outputs[1]
    kinds = {json.loads(line)["type"] for line in outputs[0].decode().splitlines()}
    assert kinds == {"box", "wave", "pivot", "event", "summary"}  # 不是「两次都是空」


@pytest.mark.parametrize("cut_min", [1800, 2005, 2790])
def test_a_database_cut_off_at_t_replays_to_a_prefix_of_the_full_run(
    repo: MarketRepo, other: MarketRepo, structure_rules: StructureRules,
    sentinel_cfg: EngineCfg, cut_min: int,
) -> None:  # fmt: skip
    """绝不读未来：只有 T 之前数据的库，回放结果就是全量回放里 T 之前的那一段。"""
    seed_bars(repo, MINUTES, spike_at=SPIKES)
    seed_bars(other, cut_min, spike_at=SPIKES)
    cut_ms = T0 + cut_min * MIN

    full, _ = replay(repo, structure_rules, sentinel_cfg)
    partial, summary = replay(other, structure_rules, sentinel_cfg)

    assert 0 < len(partial) < len(full)
    assert partial == full[: len(partial)]  # 逐行逐字节相同
    assert partial == [line for line in full if ts_of(line) <= cut_ms]  # 而且一条不少
    events = [line for line in partial if json.loads(line)["type"] == "event"]
    assert events
    assert summary["data_to_ms"] == cut_ms
    assert summary["steps"] == cut_ms // STEP - T0 // STEP + 1


def test_changing_the_future_does_not_change_the_past(
    repo: MarketRepo, other: MarketRepo, structure_rules: StructureRules, sentinel_cfg: EngineCfg
) -> None:
    seed_bars(repo, MINUTES, spike_at=SPIKES)
    seed_bars(other, MINUTES, spike_at=(*SPIKES, *range(1900, 1960)))  # MID 之后多一段放量
    plain, _ = replay(repo, structure_rules, sentinel_cfg)
    altered, _ = replay(other, structure_rules, sentinel_cfg)
    assert plain != altered
    assert [x for x in plain if ts_of(x) <= MID] == [x for x in altered if ts_of(x) <= MID]


def test_stopping_earlier_and_starting_later_select_the_same_lines(
    repo: MarketRepo, structure_rules: StructureRules, sentinel_cfg: EngineCfg
) -> None:
    seed_bars(repo, MINUTES, spike_at=SPIKES)
    full, whole = replay(repo, structure_rules, sentinel_cfg)

    early, _ = replay(repo, structure_rules, sentinel_cfg, to_ms=MID)
    assert early == [line for line in full if ts_of(line) <= MID]

    late, summary = replay(repo, structure_rules, sentinel_cfg, from_ms=MID)
    assert late == [line for line in full if ts_of(line) >= MID]  # 预热不出行，但结果不受影响
    assert summary["steps"] == (END - MID) // STEP + 1
    assert whole["steps"] == MINUTES * MIN // STEP + 1
    assert (summary["data_from_ms"], summary["data_to_ms"]) == (T0, END)

    beyond, clamped = replay(repo, structure_rules, sentinel_cfg, to_ms=END + 5 * HOUR)
    assert beyond == full  # 库里的历史到哪里，回放就到哪里
    assert clamped["steps"] == whole["steps"]


def test_summary_counts_what_was_written(
    repo: MarketRepo, structure_rules: StructureRules, sentinel_cfg: EngineCfg
) -> None:
    seed_bars(repo, MINUTES, spike_at=SPIKES)
    lines, summary = replay(repo, structure_rules, sentinel_cfg)
    rows = [json.loads(line) for line in lines]
    events = [row["event"] for row in rows if row["type"] == "event"]

    assert summary["type"] == "summary"
    assert (summary["from_ms"], summary["to_ms"], summary["step_min"]) == (T0, END, 15)
    assert summary["events"]["total"] == len(events) > 0
    by_rule = summary["events"]["by_rule"]
    assert set(by_rule) == {"box_breakout", "pivot_confirmed", "cvd_divergence"}
    assert by_rule == {rule: sum(e["rule_id"] == rule for e in events) for rule in by_rule}
    assert summary["events"]["by_cat"] == {"structure": len(events)}
    assert summary["events"]["duplicates"] == 0
    assert len({e["id"] for e in events}) == len(events)
    assert summary["state_changes"] == {
        kind: sum(row["type"] == kind for row in rows) for kind in ("box", "pivot", "wave")
    }
    assert summary["skipped_rules"] == ["liq_burst"]  # 历史里没有强平数据：整段跳过并写明
    assert summary["partly_skipped_rules"] == []
    assert summary["rule_versions"] == {
        "structure": structure_rules.rule_version, "sentinels": sentinel_cfg.rule_version,
    }  # fmt: skip
    for timeframe in ("4h", "1h"):
        boxes = summary["boxes"][timeframe]
        spread = boxes["duration_h"]
        assert boxes["count"] > 0
        assert spread["min"] <= spread["median"] <= spread["max"]
        assert spread["min"] <= spread["mean"] <= spread["max"]
    assert [ts_of(line) for line in lines] == sorted(ts_of(line) for line in lines)
    first_box = next(row for row in rows if row["type"] == "box")
    assert set(first_box) == {
        "type", "timeframe", "ts_ms", "in_range", "start_ms", "high", "low", "breakout",
    }  # fmt: skip


def test_summary_has_no_starved_rules_when_no_rule_depends_on_oi_history(
    repo: MarketRepo, structure_rules: StructureRules, sentinel_cfg: EngineCfg
) -> None:
    seed_bars(repo, MINUTES, spike_at=SPIKES)
    _, summary = replay(repo, structure_rules, sentinel_cfg)
    assert summary["starved_rules"] == {}  # 假注册表里没有依赖套单的规则


def test_trap_rules_are_starved_until_oi_history_is_long_enough(
    structure_rules: StructureRules,
) -> None:
    """套单要攒够 OI 增量样本：历史不够长时两条套单规则不可能触发，汇总里写明原因。"""
    registry = default_registry()
    need_h = structure_rules.traps.oi_min_samples * 4
    enough = T0 + need_h * HOUR

    brief: dict[Venue, tuple[int, ...]] = {"binance": (T0, T0 + 12 * HOUR)}
    short = starved_rules(brief, structure_rules, registry, enough)
    assert set(short) == {"new_trap", "trap_state"}
    assert "12.0 小时" in short["new_trap"]
    assert f"{need_h} 小时" in short["new_trap"]
    assert short["new_trap"] == short["trap_state"]

    none: dict[Venue, tuple[int, ...]] = {"binance": (), "bybit": ()}
    empty = starved_rules(none, structure_rules, registry, enough)
    assert set(empty) == {"new_trap", "trap_state"}
    assert "0.0 小时" in empty["new_trap"]

    ok: dict[Venue, tuple[int, ...]] = {
        "binance": (T0, T0 + HOUR),
        "bybit": (T0, enough),
    }  # 有一个场所够长就不算缺
    assert starved_rules(ok, structure_rules, registry, enough) == {}
    # 回放只走到 end_ms：之后才采到的快照不算数
    assert set(starved_rules(ok, structure_rules, registry, enough - HOUR)) == {
        "new_trap", "trap_state",
    }  # fmt: skip


def test_replay_leaves_the_database_untouched(
    repo: MarketRepo, structure_rules: StructureRules, sentinel_cfg: EngineCfg
) -> None:
    seed_bars(repo, MINUTES, spike_at=SPIKES)
    _, summary = replay(repo, structure_rules, sentinel_cfg)
    assert summary["events"]["total"] > 0
    assert repo.sentinel_events(0, 2**60) == ()
    assert repo.load_calc_state(META_KEY) is None
    assert load_states(repo, structure_rules) is None


def test_replay_refuses_what_it_cannot_do(
    repo: MarketRepo, structure_rules: StructureRules, sentinel_cfg: EngineCfg
) -> None:
    with pytest.raises(HistoryReplayError, match="没有主序列"):
        replay(repo, structure_rules, sentinel_cfg)
    seed_bars(repo, 600)
    with pytest.raises(HistoryReplayError, match="没有数据"):
        replay(repo, structure_rules, sentinel_cfg, from_ms=END, to_ms=END + HOUR)
    with pytest.raises(HistoryReplayError, match="不能早于"):
        ReplayWindow(END, T0, 15)
    broken = FakeCalcs(structure_rules, broken={"step_divergence"})
    with pytest.raises(RuntimeError, match="step_divergence"):  # 回放不许悄悄少算
        replay(repo, structure_rules, sentinel_cfg, fake=broken)


# ---------------------------------------------------------------- 命令行
@pytest.fixture
def env(clean_env: pytest.MonkeyPatch, tmp_path: Path) -> pytest.MonkeyPatch:
    clean_env.setenv("RELAY_INGEST_SECRET", SECRET)
    clean_env.setenv("RELAY_INGEST_URL", RELAY)
    clean_env.setenv("MARKET_DB_URL", f"sqlite:///{tmp_path / 'market.db'}")
    return clean_env


def test_parse_utc_ms_reads_dates_and_minutes_as_utc() -> None:
    assert cli_p2.parse_utc_ms("2026-12-18") == T0
    assert cli_p2.parse_utc_ms("2026-12-18T06:30") == T0 + 6 * HOUR + 30 * MIN
    assert cli_p2.parse_utc_ms("2026-12-18T08:00:00+08:00") == T0
    with pytest.raises(argparse.ArgumentTypeError):
        cli_p2.parse_utc_ms("昨天")
    parser = cli.build_parser()
    args = parser.parse_args(["history-replay", "--from", "2026-12-18", "--to", "2026-12-19"])
    assert (args.from_ms, args.to_ms, args.out, args.step_min) == (T0, T0 + 24 * HOUR, None, None)
    assert parser.parse_args(["notify-test", "--channel", "telegram"]).channel == "telegram"
    for bad in (
        ["history-replay", "--from", "2026-12-16"],
        ["history-replay", "--from", "x", "--to", "2026-12-17"],
        ["history-replay", "--from", "2026-12-16", "--to", "2026-12-17", "--step-min", "0"],
        ["notify-test"],
        ["notify-test", "--channel", "传真"],
    ):
        with pytest.raises(SystemExit):
            parser.parse_args(bad)


def test_history_replay_command_writes_the_same_file_twice(
    env: pytest.MonkeyPatch, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
    structure_rules: StructureRules, capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    store = open_repo(f"sqlite:///{tmp_path / 'market.db'}")
    seed_bars(store, MINUTES, spike_at=SPIKES)
    store.close()
    monkeypatch.setattr(cli_p2, "default_calcs", lambda: FakeCalcs(structure_rules).calcs())
    window = ["--from", "2026-12-18T12:00", "--to", "2026-12-20"]

    files = [tmp_path / "out" / "a.jsonl", tmp_path / "b.jsonl"]
    for path in files:
        assert cli.main(["history-replay", *window, "--out", str(path)]) == cli.EXIT_OK
    assert files[0].read_bytes() == files[1].read_bytes()
    summary = json.loads(files[0].read_text(encoding="utf-8").splitlines()[-1])
    assert summary["steps"] == 36 * 4 + 1
    assert summary["events"]["total"] > 0

    capsys.readouterr()
    assert cli.main(["history-replay", *window, "--step-min", "5"]) == cli.EXIT_OK
    printed = capsys.readouterr().out.splitlines()  # 不给 --out 就写到标准输出
    assert json.loads(printed[-1])["step_min"] == 5

    assert cli.main(["history-replay", *window, "--step-min", "7"]) == cli.EXIT_FAILED
    late = ["--from", "2027-01-01", "--to", "2027-01-02"]
    assert cli.main(["history-replay", *late]) == cli.EXIT_FAILED


def test_history_replay_refuses_to_upgrade_a_database_that_is_still_in_use(
    env: pytest.MonkeyPatch, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
    structure_rules: StructureRules,
) -> None:  # fmt: skip
    """回放是分析工具：旧版服务还在写的库不许被它顺手升级（那之后写入的 OI 就再也对不上口径）。"""
    path = tmp_path / "market.db"
    store = open_repo(f"sqlite:///{path}")
    seed_bars(store, MINUTES, spike_at=SPIKES)
    store.close()
    old = sqlite3.connect(path, isolation_level=None)  # 旧版服务：库停在版本 2，连接一直开着
    old.execute("PRAGMA user_version = 2")
    old.execute("INSERT INTO oi_snaps VALUES ('bybit', 'BTC', ?, 65640, 3e9)", (T0,))
    pragmas = (*engine_module._FILE_PRAGMAS, "PRAGMA busy_timeout=50")
    monkeypatch.setattr(engine_module, "_FILE_PRAGMAS", pragmas)
    monkeypatch.setattr(cli_p2, "default_calcs", lambda: FakeCalcs(structure_rules).calcs())
    out = tmp_path / "out.jsonl"
    command = ["history-replay", "--from", "2026-12-18T12:00", "--to", "2026-12-20"]

    assert cli.main([*command, "--out", str(out)]) == cli.EXIT_FAILED
    assert not out.exists()
    assert old.execute("SELECT oi_base FROM oi_snaps").fetchall() == [(65640.0,)]
    assert old.execute("PRAGMA user_version").fetchone() == (2,)

    old.close()  # 停掉旧服务之后可以正常回放
    assert cli.main([*command, "--out", str(out)]) == cli.EXIT_OK
