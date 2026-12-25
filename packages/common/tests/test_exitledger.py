"""common.exitledger：一小时最多退出三次，重启、时钟回拨、文件损坏时都不会越过上限，也不会永远不许退出。"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path

import pytest

from common.exitledger import ExitLedger

HOUR = 3_600_000
MIN = 60_000
T0 = 1_797_984_000_000


@pytest.fixture
def path(tmp_path: Path) -> Path:
    return tmp_path / "app.status.json.watchdog"


def _saved(path: Path) -> list[int]:
    saved: list[int] = json.loads(path.read_text())["exits_ms"]
    return saved


def test_three_exits_an_hour_across_restarts(path: Path) -> None:
    for n in range(3):
        decision = ExitLedger(path).record(T0 + n * MIN)  # 每次都是重启后的新进程
        assert (decision.allowed, decision.recent) == (True, n + 1)
    denied = ExitLedger(path).record(T0 + 3 * MIN)
    assert (denied.allowed, denied.recent) == (False, 3)
    assert "3 次" in denied.reason
    assert _saved(path) == [T0, T0 + MIN, T0 + 2 * MIN], "没退出就不记"
    assert [item.name for item in path.parent.iterdir()] == [path.name], "不留临时文件"


def test_an_exit_counts_for_exactly_one_hour(path: Path) -> None:
    for n in range(3):
        ExitLedger(path).record(T0 + n)
    assert not ExitLedger(path).record(T0 + HOUR - 1).allowed
    assert ExitLedger(path).record(T0 + HOUR).allowed, "满一小时的那次不再算"
    assert _saved(path) == [T0 + 1, T0 + 2, T0 + HOUR]


def test_clock_set_back_still_counts_but_not_forever(path: Path) -> None:
    """记录在「将来」：当作刚刚发生。既不能清零（会越过上限），也不能等到钟重新走到那一刻。"""
    for n in range(3):
        ExitLedger(path).record(T0 + n * MIN)
    back = T0 - 24 * HOUR
    assert not ExitLedger(path).record(back).allowed
    assert _saved(path) == [back] * 3, "换算后的时刻要写回去，否则永远过不了期"
    assert not ExitLedger(path).record(back + HOUR - 1).allowed
    assert ExitLedger(path).record(back + HOUR).allowed


@pytest.mark.parametrize(
    "content",
    ["", "{not json", "[1, 2]", '{"exits_ms": 5}', '{"exits_ms": ["x"]}', '{"exits_ms": [true]}',
     '{"other": []}', "\x00\x01"],
)  # fmt: skip
def test_damaged_file_starts_over_and_is_repaired(
    content: str, path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    path.write_text(content)
    with caplog.at_level(logging.WARNING):
        assert ExitLedger(path).record(T0).recent == 1
    assert "watchdog_ledger_damaged" in [r.getMessage() for r in caplog.records]
    assert _saved(path) == [T0], "这次起重新记账，所以损坏最多多放行一轮"


def test_no_exit_when_it_cannot_be_recorded(tmp_path: Path) -> None:
    """记不下来就不知道退过几次：宁可不退，也不能进入没有上限的重启循环。"""
    decision = ExitLedger(tmp_path / "missing" / "x.watchdog").record(T0)
    assert (decision.allowed, decision.recent) == (False, 0)
    assert "写不进" in decision.reason


def test_no_exit_without_a_place_to_record() -> None:
    decision = ExitLedger(None).record(T0)
    assert not decision.allowed
    assert "状态文件" in decision.reason


@pytest.mark.skipif(os.geteuid() == 0, reason="root 不受文件权限限制，测不出来")
def test_unreadable_file_means_no_exit(path: Path) -> None:
    """文件在、只是读不了：不能当成没退过。"""
    ExitLedger(path).record(T0)
    path.chmod(0o000)
    decision = ExitLedger(path).record(T0 + MIN)
    path.chmod(0o600)
    assert not decision.allowed
    assert "读不了" in decision.reason
    assert _saved(path) == [T0]
