"""交换文件的磁盘读写：失败时报清楚、不留半截文件。"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from quant.exchange import ExchangeError, lines_checksum
from research._exchange_io import (
    prepare_directory,
    read_checked,
    read_text,
    write_lines,
    write_text,
)
from research.errors import ResearchError


def test_lines_round_trip_with_rows_and_checksum(tmp_path: Path) -> None:
    path = tmp_path / "a.jsonl"
    rows, checksum = write_lines(path, ["一", "b"])
    assert (rows, checksum) == (2, lines_checksum(["一", "b"]))
    assert read_checked(path, str, (rows, checksum)) == ["一", "b"]
    assert [p.name for p in tmp_path.iterdir()] == ["a.jsonl"]


def test_a_failure_halfway_leaves_nothing_behind(tmp_path: Path) -> None:
    def broken() -> Iterator[str]:
        yield "a"
        raise ExchangeError("坏值")

    with pytest.raises(ResearchError, match="第 2 行写不出去: 坏值"):
        write_lines(tmp_path / "a.jsonl", broken())
    assert not list(tmp_path.iterdir())


def test_an_older_file_survives_a_failed_rewrite(tmp_path: Path) -> None:
    path = tmp_path / "a.jsonl"
    write_lines(path, ["旧"])

    def broken() -> Iterator[str]:
        yield "新"
        raise RuntimeError("别处的错误")

    with pytest.raises(RuntimeError):
        write_lines(path, broken())
    assert path.read_text(encoding="utf-8") == "旧\n"
    assert [p.name for p in tmp_path.iterdir()] == ["a.jsonl"]


def test_disk_errors_name_the_path(tmp_path: Path) -> None:
    (tmp_path / "busy").write_text("x", encoding="utf-8")
    inside = tmp_path / "busy" / "a"
    for action in (
        lambda: write_lines(inside, ["a"]), lambda: write_text(inside, "a"),
        lambda: read_text(inside), lambda: prepare_directory(inside),
        lambda: read_checked(inside, str, None),
    ):  # fmt: skip
        with pytest.raises(ResearchError, match="busy"):
            action()


def test_text_that_is_not_utf8_is_a_read_error(tmp_path: Path) -> None:
    path = tmp_path / "a"
    path.write_bytes(b"\xff\xfe")
    with pytest.raises(ResearchError, match="UnicodeDecodeError"):
        read_text(path)
    with pytest.raises(ResearchError, match="UnicodeDecodeError"):
        read_checked(path, str, None)
