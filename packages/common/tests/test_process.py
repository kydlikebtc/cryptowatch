"""common.process：常驻内存的读数在两种系统上单位一致、随实际占用变化，读不到时是 None 而不是 0。"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from common import process
from common.process import MemoryUsage, memory_usage

MIB = 1024 * 1024


def _ps_rss_mb() -> float:
    """系统自己的说法（`ps` 的单位在两种系统上都是 KiB）。"""
    try:
        out = subprocess.run(  # noqa: S603
            ["/bin/ps", "-o", "rss=", "-p", str(os.getpid())],
            check=False, capture_output=True, text=True,
        )  # fmt: skip
    except OSError:
        pytest.skip("这里不让执行 ps")
    if out.returncode != 0 or not out.stdout.strip():
        pytest.skip("这里不让执行 ps")
    return int(out.stdout) / 1024


def test_reading_matches_what_the_system_says() -> None:
    used = memory_usage()
    assert used.rss_mb is not None
    assert used.rss_mb == pytest.approx(_ps_rss_mb(), rel=0.2)


def test_reading_is_in_megabytes_and_follows_the_real_usage() -> None:
    code = (
        "from common.process import memory_usage\n"
        "before = memory_usage().rss_mb\n"
        "block = bytearray(b'x') * (200 * 1024 * 1024)\n"
        "held = memory_usage()\n"
        "del block\n"
        "print(before, held.rss_mb, memory_usage().peak_rss_mb)\n"
    )
    out = subprocess.run([sys.executable, "-c", code], check=True, capture_output=True, text=True)  # noqa: S603
    before, held, peak = (float(part) for part in out.stdout.split())
    assert 5 < before < 200, "一个刚起来的解释器占几十 MB：差 1024 倍就会落在这个范围外"
    assert held - before == pytest.approx(200, abs=20)
    assert peak >= held - 1, "峰值在释放之后仍然记得"


def test_peak_unit_differs_between_systems(monkeypatch: pytest.MonkeyPatch) -> None:
    """`ru_maxrss`：macOS 是字节，Linux 是 KiB。"""
    monkeypatch.setattr(process, "_max_rss", lambda: 300 * MIB)
    monkeypatch.setattr(sys, "platform", "darwin")
    assert process.peak_rss_mb() == 300.0
    monkeypatch.setattr(process, "_max_rss", lambda: 300 * 1024)
    monkeypatch.setattr(sys, "platform", "linux")
    assert process.peak_rss_mb() == 300.0


def test_linux_reads_resident_pages_from_statm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    statm = tmp_path / "statm"
    pages = 150 * MIB // os.sysconf("SC_PAGE_SIZE")
    statm.write_text(f"999999 {pages} 100 1 0 2000 0\n")
    monkeypatch.setattr(process, "_STATM", statm)
    monkeypatch.setattr(sys, "platform", "linux")
    assert process.rss_mb() == 150.0


@pytest.mark.parametrize("content", [None, "", "abc def", "12"])
def test_unreadable_is_none_not_zero(
    content: str | None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    statm = tmp_path / "statm"
    if content is not None:
        statm.write_text(content)
    monkeypatch.setattr(process, "_STATM", statm)
    monkeypatch.setattr(sys, "platform", "linux")
    assert process.rss_mb() is None


def test_other_systems_report_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    assert memory_usage() == MemoryUsage(None, None)
