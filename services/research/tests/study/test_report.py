"""运行登记与报告骨架：首行的假设个数、留出集开封计数、产物只追加。"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from common.clock import FixedClock
from research.commands import CommandContext
from research.config import Settings
from research.errors import ResearchError, StorageError
from research.storage.engine import ResearchStore
from research.study import _registry
from research.study.report import ReportHead, finish_run, head_lines, start_run

NOW = 1_798_000_000_123
HASH = "a1b2c3d4" + "0" * 56


def head(**changes: Any) -> ReportHead:
    fields: dict[str, Any] = {
        "n_hypotheses": 188, "holdout_opens": 0, "holdout_opens_all": 0, "data_hash": HASH,
        "code_rev": "abc1234",
        "span_ms": (1_704_067_200_000, 1_767_225_600_000), "n_bars": 4386, "n_eff": 243,
        "market_note": None,
    }  # fmt: skip
    return ReportHead(**{**fields, **changes})


@pytest.fixture
def ctx(tmp_path: Path) -> CommandContext:
    return CommandContext(Settings(RESEARCH_DATA_DIR=tmp_path), FixedClock(NOW))


def test_first_line_states_hypotheses_and_expected_false_positives() -> None:
    lines = head_lines(head())
    assert lines[0] == "本次检验了 188 个假设，按 5% 显著性预期约 9.4 个假阳性。"
    assert lines[1] == "留出集已查看：本份数据 0 次 / 全部数据 0 次。"
    assert "4386 个正式格" in lines[2]
    assert "有效样本数约 243" in lines[2]
    assert "2024-01-01" in lines[2]
    assert "abc1234" in lines[3]


def test_holdout_line_gives_both_counts() -> None:
    """面板一延长数据版本就变，只报「这份数据」的次数会归零：两个数写在同一行。"""
    lines = head_lines(head(holdout_opens=0, holdout_opens_all=3))
    assert lines[1] == "留出集已查看：本份数据 0 次 / 全部数据 3 次。"


@pytest.mark.parametrize(("k", "shown"), [(0, "0"), (1, "0.05"), (20, "1"), (4, "0.2")])
def test_expected_false_positives_are_not_rounded_away(k: int, shown: str) -> None:
    assert f"约 {shown} 个假阳性" in head_lines(head(n_hypotheses=k))[0]


def test_market_note_is_appended_only_when_present() -> None:
    assert len(head_lines(head())) == 4
    assert head_lines(head(market_note="样本只有 63 天。"))[-1] == "样本只有 63 天。"


def test_start_run_registers_before_returning_and_creates_the_directory(
    ctx: CommandContext, store: ResearchStore
) -> None:
    run = start_run(ctx, store, "factors", HASH, {"b": 1, "a": "甲"}, unseal_holdout=True)
    assert run.run_id == "factors-20261223T042640123Z-a1b2c3d4"
    assert store.runs.get(run.run_id) == run
    assert (run.params_json, run.finished_ms, run.started_ms) == ('{"a":"甲","b":1}', None, NOW)
    assert (ctx.settings.runs_dir / run.run_id).is_dir()
    assert store.runs.holdout_opens(HASH) == 1, "中途失败也算开过封"
    with pytest.raises(StorageError, match="已存在"):
        start_run(ctx, store, "factors", HASH, {}, unseal_holdout=False)


def test_finish_run_writes_the_head_first_and_completes_the_record(
    ctx: CommandContext, store: ResearchStore
) -> None:
    run = start_run(ctx, store, "events", HASH, {}, unseal_holdout=False)
    path = finish_run(ctx, store, run, head(), {"结果": [{"n": 30, "ic": None}]})
    assert path == ctx.settings.runs_dir / run.run_id / "report.json"
    text = path.read_text(encoding="utf-8")
    report = json.loads(text)
    assert list(report)[:2] == ["head", "run"]
    assert report["head"]["lines"][0].startswith("本次检验了 188 个假设")
    assert report["head"]["n_eff"] == 243
    assert report["结果"] == [{"n": 30, "ic": None}]
    assert "甲" not in text
    saved = store.runs.get(run.run_id)
    assert saved is not None
    assert (saved.finished_ms, saved.n_hypotheses) == (NOW, 188)
    assert json.loads(saved.summary_json or "")["n_eff"] == 243


@pytest.mark.parametrize("body", [{"x": float("nan")}, {"head": 1}, {"x": object()}])
def test_unwritable_reports_leave_the_run_unfinished(
    ctx: CommandContext, store: ResearchStore, body: dict[str, Any]
) -> None:
    run = start_run(ctx, store, "factors", HASH, {}, unseal_holdout=False)
    with pytest.raises(ResearchError):
        finish_run(ctx, store, run, head(), body)
    saved = store.runs.get(run.run_id)
    assert saved is not None
    assert saved.finished_ms is None
    assert not (ctx.settings.runs_dir / run.run_id / "report.json").exists()


def test_reports_are_never_overwritten(ctx: CommandContext, store: ResearchStore) -> None:
    run = start_run(ctx, store, "factors", HASH, {}, unseal_holdout=False)
    finish_run(ctx, store, run, head(), {})
    with pytest.raises(ResearchError):
        finish_run(ctx, store, run, head(), {})


def test_directory_failures_become_research_errors(tmp_path: Path, store: ResearchStore) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("x")
    ctx = CommandContext(Settings(RESEARCH_DATA_DIR=blocker), FixedClock(NOW))
    with pytest.raises(ResearchError, match="目录"):
        start_run(ctx, store, "factors", HASH, {}, unseal_holdout=False)


def _git(results: dict[str, Any]) -> Callable[..., Any]:
    def run(command: list[str], **_: Any) -> Any:
        result = results[command[-1] if command[-1] in results else "HEAD"]
        if isinstance(result, Exception):
            raise result
        return subprocess.CompletedProcess(command, 0, stdout=result, stderr="")

    return run


@pytest.mark.parametrize(
    ("results", "expected"),
    [
        ({"HEAD": "abc1234\n", "--porcelain": ""}, "abc1234"),
        ({"HEAD": "abc1234\n", "--porcelain": " M a.py\n"}, "abc1234-dirty"),
        ({"HEAD": FileNotFoundError("git")}, "unknown"),
        ({"HEAD": subprocess.CalledProcessError(128, "git")}, "unknown"),
        ({"HEAD": subprocess.TimeoutExpired("git", 5)}, "unknown"),
        ({"HEAD": "\n", "--porcelain": ""}, "unknown"),
    ],
)
def test_code_revision_falls_back_to_unknown(
    monkeypatch: pytest.MonkeyPatch, results: dict[str, Any], expected: str
) -> None:
    monkeypatch.setattr(subprocess, "run", _git(results))
    assert _registry.code_rev() == expected
