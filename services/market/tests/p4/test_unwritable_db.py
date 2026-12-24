"""行情库写不进时的 P4 离线命令：会写库的一开始就失败，只读的照常能用。"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from common.clock import FixedClock
from common.dbaccess import ACCESS_HINT
from market.p4 import cli
from market.p4.panel_job import load_factors
from market.p4.storage import open_p4_store
from market.storage.repo import open_repo
from quant.factors.spec import FactorValue
from quant.series import DAY_MS

from .helpers import SYMBOL, T0
from .long_world import build_world, write_export
from .scorer_rig import TRAINED, logged, trained_rules, write_rules

needs_permissions = pytest.mark.skipif(os.geteuid() == 0, reason="root 不受文件权限限制，测不出来")
CLOCK = FixedClock(T0 + DAY_MS)


@pytest.fixture
def path(clean_env: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """建好 P4 表、有一格因子值、已经正常关掉的行情库。"""
    path = tmp_path / "market.db"
    clean_env.setenv("RELAY_INGEST_SECRET", "p4-unwritable-test")
    clean_env.setenv("MARKET_DB_URL", f"sqlite:///{path}")
    spec = load_factors(None).factors[0]
    value = FactorValue(
        factor_id=spec.id, version=spec.version, ts_ms=T0, official=True, raw=1.0, cat=None,
        norm=0.5, coverage=1.0, baseline_n=1, seed_share=0.0, reason=None, as_of_ms=T0,
    )  # fmt: skip
    repo = open_repo(f"sqlite:///{path}")
    open_p4_store(repo, SYMBOL, T0).upsert_factor_values([value], "live")
    repo.close()
    return path


def _writing_argv(command: str, folder: Path) -> list[str]:
    """参数里的输入文件故意不存在：库要在读它们之前就验好。"""
    missing = str(folder / "missing")
    if command == "import-baseline":
        return [command, "--file", missing]
    if command == "outcomes-import":
        return [command, "--events", missing, "--bars", missing]
    rules = folder / "rules"
    rules.mkdir()
    write_rules(rules, trained_rules())
    return [command, "--rules", str(rules / f"{TRAINED}.json"), "--from", "2026-12-17",
            "--to", "2026-12-18"]  # fmt: skip


@needs_permissions
@pytest.mark.parametrize("command", ["import-baseline", "outcomes-import", "rescore"])
def test_writing_commands_refuse_an_unwritable_database(
    path: Path, tmp_path: Path, caplog: pytest.LogCaptureFixture, command: str
) -> None:
    argv = _writing_argv(command, tmp_path)
    path.chmod(0o444)
    assert cli.main(argv, clock=CLOCK) == cli.EXIT_FAILED
    context = logged(caplog, "db_engine_failed")
    assert (context["hint"], context["process_uid"]) == (ACCESS_HINT, os.geteuid())
    assert context["files"]["market.db"] == f"uid={os.geteuid()} mode=0o444"
    assert ACCESS_HINT in logged(caplog, "command_failed")["error"]


@needs_permissions
def test_export_panel_works_on_an_unwritable_database(path: Path, tmp_path: Path) -> None:
    path.chmod(0o444)
    out = tmp_path / "panel.jsonl"
    argv = ["export-panel", "--from", "2026-12-17", "--to", "2026-12-18T00:00", "--out", str(out)]
    assert cli.main(argv, clock=CLOCK) == cli.EXIT_OK
    assert len(out.read_text(encoding="utf-8").splitlines()) == 1


@needs_permissions
def test_replay_diff_works_on_an_unwritable_database(path: Path, tmp_path: Path) -> None:
    world = build_world(days=2)
    repo = open_repo(f"sqlite:///{path}")
    for bars in world.minutes.values():
        repo.upsert_bars_1m(bars)
    repo.close()
    write_export(tmp_path / "in", world)
    path.chmod(0o444)
    out = tmp_path / "diff.jsonl"
    argv = ["replay-diff", "--bars", str(tmp_path / "in"), "--out", str(out)]
    assert cli.main(argv, clock=CLOCK) == cli.EXIT_OK
    assert out.stat().st_size > 0
