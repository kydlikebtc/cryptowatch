"""命令行：解析、参数对象、惰性分派与退出码。"""

from __future__ import annotations

import importlib
import inspect
import runpy
from collections.abc import Callable
from pathlib import Path
from typing import Any, get_type_hints

import pytest

from common.clock import SystemClock
from research import cli, commands
from research.cli import COMMANDS, build_parser, main, parse_time, parse_windows
from research.config import load_settings
from research.errors import ResearchError

T1 = 1_609_459_200_000
T2 = 1_640_995_200_000
RANGE = ["--from", "2021-01-01", "--to", "2022-01-01"]

CASES: dict[str, tuple[list[str], object]] = {
    "backfill": (["--source", "bybit"], commands.BackfillArgs("bybit", 1_577_836_800_000, None)),
    "status": ([], commands.StatusArgs()),
    "export bars": ([*RANGE, "--out", "d"], commands.ExportBarsArgs(T1, T2, Path("d"))),
    "export panel": (
        ["--panel", "p", "--seedable", "--out", "f"],
        commands.ExportPanelArgs("p", True, Path("f")),
    ),
    "import p2": (["d"], commands.ImportP2Args(Path("d"))),
    "import market-panel": (["f"], commands.ImportPanelArgs(Path("f"))),
    "panel build": (RANGE, commands.PanelBuildArgs(T1, T2, None)),
    "study factors": (
        ["--panel", "p", "--windows", "24,4"],
        commands.StudyFactorsArgs("p", (4, 24), False),
    ),
    "study events": (
        ["--split-by", "P_funding_8h", "--panel", "p", "--unseal-holdout"],
        commands.StudyEventsArgs(None, (1, 4, 24, 72), "P_funding_8h", "p", True),
    ),
    "fit scorer": (
        ["--panel", "p", "--version", "scorer_v1_0"],
        commands.FitScorerArgs("p", "scorer_v1_0"),
    ),
    "eval scorer": (
        ["--panel", "p", "--rules", "r.json"],
        commands.EvalScorerArgs("p", Path("r.json"), None, False),
    ),
    "pivots init": (["--panel", "p", "--out", "f"], commands.PivotsInitArgs("p", Path("f"))),
}


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("RESEARCH_FROM", "RESEARCH_SYMBOL", "RESEARCH_BACKFILL_RATE_SHARE"):
        monkeypatch.delenv(name, raising=False)


def _argv(name: str) -> list[str]:
    return [*name.split(), *CASES[name][0]]


def test_every_command_has_a_case() -> None:
    assert list(CASES) == [" ".join(c.path) for c in COMMANDS]


@pytest.mark.parametrize("name", list(CASES))
def test_arguments_are_parsed_into_the_handlers_type(name: str) -> None:
    ns = build_parser().parse_args(_argv(name))
    args = ns.command.build(ns, load_settings())
    assert args == CASES[name][1]
    module, _, function = ns.command.handler.partition(":")
    handler = getattr(importlib.import_module(module), function)
    hints = get_type_hints(handler)
    assert list(inspect.signature(handler).parameters) == ["ctx", "args"]
    assert (hints["ctx"], hints["args"], hints["return"]) == (
        commands.CommandContext, type(args), int,
    )  # fmt: skip


def _replace(monkeypatch: pytest.MonkeyPatch, handler: Callable[..., int]) -> list[Any]:
    calls: list[Any] = []

    def record(ctx: commands.CommandContext, args: object) -> int:
        calls.append((ctx, args))
        return handler()

    monkeypatch.setattr(cli, "_resolve", lambda _name: record)
    return calls


def test_handler_receives_context_and_its_exit_code_is_returned(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _replace(monkeypatch, lambda: 0)
    assert main(["status"]) == 0
    ctx, args = calls[0]
    assert (ctx.settings.symbol, args) == ("BTC", commands.StatusArgs())
    assert isinstance(ctx.clock, SystemClock)
    _replace(monkeypatch, lambda: 1)
    assert main(["status"]) == 1


@pytest.mark.parametrize(
    ("error", "event"),
    [
        (NotImplementedError(), "command_not_implemented"),
        (ResearchError("面板不存在"), "command_failed"),
        (KeyboardInterrupt(), "command_interrupted"),
        (RuntimeError("意外"), "command_crashed"),
    ],
)
def test_failures_become_exit_code_one_with_a_log(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    error: BaseException,
    event: str,
) -> None:
    def boom() -> int:
        raise error

    _replace(monkeypatch, boom)
    assert main(["status"]) == 1
    captured = capsys.readouterr()
    assert event in captured.err + captured.out


def test_resolve_imports_lazily() -> None:
    assert cli._resolve("research.backfill:run_status").__name__ == "run_status"


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["unknown"],
        ["export"],
        ["export", "bars", "--out", "d"],
        ["export", "bars", "--from", "昨天", "--to", "2022-01-01", "--out", "d"],
        ["study", "factors", "--panel", "p", "--windows", "0,4"],
        ["study", "factors", "--panel", "p", "--windows", "a"],
        ["fit", "scorer", "--panel", "p", "--version", "v", "--unseal-holdout"],
    ],
)
def test_usage_errors_exit_with_two(argv: list[str]) -> None:
    with pytest.raises(SystemExit) as excinfo:
        main(argv)
    assert excinfo.value.code == 2


def test_semantic_argument_errors_return_two(monkeypatch: pytest.MonkeyPatch) -> None:
    assert main(["export", "bars", "--from", "2022-01-01", "--to", "2021-01-01", "--out", "d"]) == 2
    assert main(["study", "events", "--split-by", "P_funding_8h"]) == 2
    monkeypatch.setenv("RESEARCH_SYMBOL", "btc!")
    assert main(["status"]) == 2


def test_parse_time_accepts_dates_datetimes_and_millis() -> None:
    assert parse_time("2021-01-01") == parse_time("2021-01-01T00:00:00+00:00") == T1
    assert parse_time("2021-01-01T08:00:00+08:00") == T1
    assert parse_time(str(T1)) == T1
    assert parse_windows("72, 4,24,4") == (4, 24, 72)


def test_module_entrypoint(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.argv", ["research", "status"])
    monkeypatch.setattr("research.backfill.run_status", lambda ctx, args: 0)
    with pytest.raises(SystemExit) as excinfo:
        runpy.run_module("research", run_name="__main__")
    assert excinfo.value.code == 0
