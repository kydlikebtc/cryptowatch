"""`python -m market.p4`：注册表、三个交换命令走通、可预期的失败给退出码而不是堆栈。"""

from __future__ import annotations

import importlib
import json
import logging
import subprocess
import sys
from pathlib import Path

import pytest

from common.clock import FixedClock
from market.p4 import cli
from market.p4.panel_job import load_factors
from market.p4.storage import open_p4_store
from market.storage.repo import MarketRepo, open_repo
from quant.exchange import SUMMARY_FILE, parse_summary
from quant.factors.spec import FactorValue
from quant.series import DAY_MS

from .helpers import SYMBOL, T0
from .long_world import World, build_world, write_export

SECRET = "p4-cli-test"


@pytest.fixture(scope="module")
def world() -> World:
    return build_world(days=6)


@pytest.fixture
def db(clean_env: pytest.MonkeyPatch, tmp_path: Path) -> str:
    url = f"sqlite:///{tmp_path / 'market.db'}"
    clean_env.setenv("RELAY_INGEST_SECRET", SECRET)
    clean_env.setenv("MARKET_DB_URL", url)
    return url


def fill(url: str, world: World) -> None:
    repo: MarketRepo = open_repo(url)
    for bars in world.minutes.values():
        repo.upsert_bars_1m(bars)
    repo.close()


def events_of(caplog: pytest.LogCaptureFixture) -> dict[str, dict[str, object]]:
    return {r.getMessage(): getattr(r, "ctx", {}) for r in caplog.records}


# ---------------------------------------------------------------- 注册表
def test_every_registered_handler_exists() -> None:
    names = [command.name for command in cli.COMMANDS]
    assert len(set(names)) == len(names)
    assert {"long-replay", "export-panel", "replay-diff"} <= set(names)
    for command in cli.COMMANDS:
        module, _, function = command.handler.partition(":")
        assert callable(getattr(importlib.import_module(module), function))


def test_building_the_parser_does_not_load_the_calculators() -> None:
    """只为看帮助就加载全部计算器太慢，也会让一个坏模块拖垮所有命令。"""
    code = (
        "import sys, market.p4.cli as c; c.build_parser(); "
        "sys.exit(any(m.startswith('market.p4.longreplay') for m in sys.modules))"
    )
    assert subprocess.run([sys.executable, "-c", code], check=False).returncode == 0  # noqa: S603


@pytest.mark.parametrize(
    "argv",
    [
        [], ["nope"], ["long-replay", "--bars", "x"],
        ["export-panel", "--from", "昨天", "--to", "2026-12-01", "--out", "x"],
    ],
)  # fmt: skip
def test_bad_arguments_exit_with_usage(argv: list[str]) -> None:
    with pytest.raises(SystemExit) as caught:
        cli.main(argv)
    assert caught.value.code == 2


# ---------------------------------------------------------------- 走通
def test_long_replay_and_diff_run_end_to_end(
    world: World, db: str, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    fill(db, world)
    write_export(tmp_path / "in", world)
    bars = ["--bars", str(tmp_path / "in")]
    assert cli.main(["long-replay", *bars, "--out", str(tmp_path / "out")]) == 0
    summary = parse_summary((tmp_path / "out" / SUMMARY_FILE).read_text(encoding="utf-8"))
    assert summary.steps == 6 * 96 + 1

    report = tmp_path / "reports" / "diff.jsonl"
    assert cli.main(["replay-diff", *bars, "--out", str(report)]) == 0
    last = json.loads(report.read_text(encoding="utf-8").splitlines()[-1])
    assert (last["type"], last["unexpected"]) == ("summary", 0)
    assert events_of(caplog)["replay_diff_written"]["unexpected"] == 0


def test_per_step_logs_are_muted_and_restored(
    world: World, db: str, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """几十万步逐步打日志会淹没进度；命令跑完要恢复原来的级别。"""
    caplog.set_level(logging.DEBUG)
    before = logging.getLogger("market.calc").level
    write_export(tmp_path / "in", world.cut(world.first_ms + 2 * DAY_MS))
    argv = ["long-replay", "--bars", str(tmp_path / "in"), "--out", str(tmp_path / "out")]
    assert cli.main(argv) == 0
    noisy = [r for r in caplog.records if r.name.startswith("market.calc") and r.levelno < 30]
    assert not noisy
    assert logging.getLogger("market.calc").level == before


def test_export_panel_uses_the_configured_symbol_and_clock(db: str, tmp_path: Path) -> None:
    spec = load_factors(None).factors[0]
    value = FactorValue(
        factor_id=spec.id, version=spec.version, ts_ms=T0, official=True, raw=1.0, cat=None,
        norm=0.5, coverage=1.0, baseline_n=1, seed_share=0.0, reason=None, as_of_ms=T0,
    )  # fmt: skip
    repo = open_repo(db)
    open_p4_store(repo, SYMBOL, T0).upsert_factor_values([value], "live")
    repo.close()
    out = tmp_path / "panel.jsonl"
    argv = ["export-panel", "--from", "2026-12-17", "--to", "2026-12-18T00:00", "--out", str(out)]
    assert cli.main(argv, clock=FixedClock(T0 + DAY_MS)) == 0
    assert len(out.read_text(encoding="utf-8").splitlines()) == 1
    note = json.loads((tmp_path / "panel.jsonl.meta.json").read_text(encoding="utf-8"))
    assert (note["rows"], note["created_ms"]) == (1, T0 + DAY_MS)


# ---------------------------------------------------------------- 失败路径
def test_missing_configuration_exits_2(clean_env: pytest.MonkeyPatch, tmp_path: Path) -> None:
    argv = ["long-replay", "--bars", str(tmp_path), "--out", str(tmp_path / "o")]
    assert cli.main(argv) == 2


def test_incomplete_export_exits_1(
    db: str, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    argv = ["long-replay", "--bars", str(tmp_path), "--out", str(tmp_path / "o")]
    assert cli.main(argv) == 1
    assert "manifest.json" in str(events_of(caplog)["command_failed"]["error"])


def test_an_export_of_another_symbol_is_refused(
    world: World, db: str, clean_env: pytest.MonkeyPatch, tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    clean_env.setenv("MARKET_SYMBOL", "ETH")
    write_export(tmp_path / "in", world.cut(world.first_ms + DAY_MS))
    argv = ["long-replay", "--bars", str(tmp_path / "in"), "--out", str(tmp_path / "o")]
    assert cli.main(argv) == 1
    assert "BTC" in str(events_of(caplog)["command_failed"]["error"])


def test_unexpected_crashes_are_logged_with_a_trace(
    db: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def boom(*_: object) -> None:
        raise RuntimeError("坏了")

    monkeypatch.setattr("market.p4._exchange_commands.run_long_replay_command", boom)
    assert cli.main(["long-replay", "--bars", "a", "--out", "b"]) == 1
    (record,) = [r for r in caplog.records if r.getMessage() == "command_crashed"]
    assert record.exc_info is not None
