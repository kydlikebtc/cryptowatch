"""交换文件的磁盘写入：失败时报清楚、不留半截文件（读的一侧见 `test_longframes.py`）。"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from market.p4._exchange_io import (
    ExchangeFileError,
    prepare_directory,
    read_checked,
    write_lines,
    write_text,
)
from quant.exchange import lines_checksum


def test_lines_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "a.jsonl"
    rows, checksum = write_lines(path, ["一", "b"])
    assert (rows, checksum) == (2, lines_checksum(["一", "b"]))
    assert read_checked(path, str, rows, checksum) == ("一", "b")
    assert [p.name for p in tmp_path.iterdir()] == ["a.jsonl"]


def test_a_failed_rewrite_keeps_the_old_file_only(tmp_path: Path) -> None:
    path = tmp_path / "a.jsonl"
    write_text(path, "旧\n")

    def broken() -> Iterator[str]:
        yield "新"
        raise RuntimeError("别处的错误")

    with pytest.raises(RuntimeError, match="别处"):
        write_lines(path, broken())
    assert path.read_text(encoding="utf-8") == "旧\n"
    assert [p.name for p in tmp_path.iterdir()] == ["a.jsonl"]


def test_disk_errors_name_the_path(tmp_path: Path) -> None:
    (tmp_path / "busy").write_text("x", encoding="utf-8")
    inside = tmp_path / "busy" / "a"
    for action in (
        lambda: write_lines(inside, ["a"]), lambda: write_text(inside, "a"),
        lambda: prepare_directory(inside), lambda: read_checked(inside, str, 0, ""),
    ):  # fmt: skip
        with pytest.raises(ExchangeFileError, match="busy"):
            action()
