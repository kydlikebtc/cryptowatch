"""双进程实测（规格 2.5、第 14 节）：另一个进程用行情服务的真实存储代码持续写，本进程只读。

覆盖：普通权限与只读权限下边写边读、只读权限下没有任何写操作、写方正常退出 / 被杀 / 重启。
"""

from __future__ import annotations

import fcntl
import json
import os
import subprocess
import sys
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

from chain.domain import MktBar1m
from chain.marketdb.connection import open_readonly
from chain.marketdb.reader import SqliteMarketReader
from chain.testing import ManualClock

from .market_files import bar, make_market_db

T0 = 1_797_984_000_000
MIN = 60_000
BATCH = 40
WRITER = Path(__file__).with_name("market_writer.py")
FOREVER = 2**62
PATIENCE_S = 20

needs_permissions = pytest.mark.skipif(os.geteuid() == 0, reason="root 不受文件权限限制，测不出来")


@dataclass(slots=True)
class Writer:
    """写方进程；`stop()` 让它正常退出并返回汇总。"""

    process: subprocess.Popen[str]

    def stop(self) -> dict[str, int]:
        out, _ = self.process.communicate("stop\n", timeout=20)
        assert self.process.returncode == 0
        summary: dict[str, int] = json.loads(out.strip().splitlines()[-1])
        return summary


class Market:
    """一个临时的行情库目录，外加起写方、切换只读权限的动作。"""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.path = folder / "market.db"
        self._writers: list[Writer] = []

    def start_writer(self, start_ms: int = T0) -> Writer:
        args = [sys.executable, str(WRITER), str(self.path), str(start_ms), str(BATCH), "30"]
        process = subprocess.Popen(  # noqa: S603
            args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
        )
        assert process.stdout is not None
        assert process.stdout.readline().strip() == "ready"
        writer = Writer(process)
        self._writers.append(writer)
        return writer

    def freeze(self) -> None:
        """文件与目录全部改成只读：此后打开的句柄等同于只读挂载；已打开的写方不受影响。"""
        for item in self.folder.iterdir():
            item.chmod(0o444)
        self.folder.chmod(0o555)

    def thaw(self) -> None:
        self.folder.chmod(0o755)
        for item in self.folder.iterdir():
            item.chmod(0o644)

    def fingerprint(self) -> dict[str, tuple[int, bytes]]:
        return {p.name: (p.stat().st_mtime_ns, p.read_bytes()) for p in self.folder.iterdir()}

    def cleanup(self) -> None:
        for writer in self._writers:
            if writer.process.poll() is None:
                writer.process.kill()
                writer.process.communicate()
        self.thaw()


@pytest.fixture
def market(tmp_path: Path) -> Iterator[Market]:
    folder = tmp_path / "market"
    folder.mkdir()
    env = Market(folder)
    yield env
    env.cleanup()


def _reader(market: Market) -> SqliteMarketReader:
    return SqliteMarketReader(market.path, ManualClock(T0))


def _assert_consistent(bars: tuple[MktBar1m, ...]) -> None:
    """只看得到完整的事务：批次齐全、分钟连续、同一批代数相同、补上的买卖量属于同一批。"""
    assert bars
    assert len(bars) % BATCH == 0
    assert [b.open_ms for b in bars] == [T0 + n * MIN for n in range(len(bars))]
    for start in range(0, len(bars), BATCH):
        assert len({b.vol_base for b in bars[start : start + BATCH]}) == 1
    assert all(b.buy_base is not None for b in bars if b.venue == "binance")


def _follow(reader: SqliteMarketReader, seconds: float, steps: int) -> None:
    """连续读至少 `seconds` 秒，并且要看到至少 `steps` 个不同的进度；进度只许前进。"""
    seen: list[int] = []
    started = time.monotonic()
    while time.monotonic() < started + seconds or len(set(seen)) < steps:
        assert time.monotonic() < started + PATIENCE_S, f"读方没有跟上写方，只看到 {set(seen)}"
        for venue in ("binance", "bybit"):
            _assert_consistent(reader.bars_1m(venue, "perp", "BTC", 0, FOREVER))
        latest = reader.latest_bar_ms("binance", "perp", "BTC")
        assert latest is not None
        seen.append(latest)
        assert all(m.complete for m in reader.liq_minutes("BTC", T0, T0 + 10 * MIN))
    assert seen == sorted(seen), "读到的进度不许倒退"


def _open_modes(folder: Path) -> dict[str, int]:
    """开一条与读取器相同的连接，看系统层面每个文件的打开方式（O_RDONLY / O_RDWR）。"""
    conn, _version = open_readonly(folder / "market.db", 5.0)
    wanted = {(p.stat().st_dev, p.stat().st_ino): p.name for p in folder.iterdir()}
    modes: dict[str, int] = {}
    for fd in range(3, 256):
        try:
            stat = os.fstat(fd)
            flags = fcntl.fcntl(fd, fcntl.F_GETFL)
        except OSError:
            continue
        name = wanted.get((stat.st_dev, stat.st_ino))
        if name is not None:
            modes[name] = max(modes.get(name, 0), flags & os.O_ACCMODE)
    conn.close()
    return modes


def test_reading_while_the_market_service_writes(market: Market) -> None:
    writer = market.start_writer()
    reader = _reader(market)
    _follow(reader, 1.5, steps=6)
    assert _open_modes(market.folder)["market.db"] == os.O_RDONLY
    summary = writer.stop()
    assert summary["checkpoint_busy"] == 0, "读方不许拖住写方的 checkpoint"
    assert reader.latest_bar_ms("binance", "perp", "BTC") == summary["last_ms"]
    reader.close()


@needs_permissions
def test_read_only_permissions_with_a_live_writer(market: Market) -> None:
    writer = market.start_writer()
    market.freeze()
    before = {p.name for p in market.folder.iterdir()}
    reader = _reader(market)
    _follow(reader, 1.5, steps=6)
    assert _open_modes(market.folder) == {
        "market.db": os.O_RDONLY,
        "market.db-wal": os.O_RDONLY,
        "market.db-shm": os.O_RDONLY,
    }, "三个文件都以只读方式打开，进程从系统层面就不可能写"
    assert {p.name for p in market.folder.iterdir()} == before
    assert writer.stop()["checkpoint_busy"] == 0
    reader.close()


@needs_permissions
def test_no_byte_changes_when_nobody_else_is_writing(market: Market) -> None:
    """写方被强杀后只剩读方：读取前后目录里每个文件的内容与修改时间都不变。"""
    writer = market.start_writer()
    writer.process.kill()
    writer.process.communicate()
    market.freeze()
    before = market.fingerprint()
    assert "market.db-wal" in before
    reader = _reader(market)
    for _ in range(20):
        _assert_consistent(reader.bars_1m("bybit", "perp", "BTC", 0, FOREVER))
        reader.liq_minutes("BTC", 0, FOREVER)
        reader.health()
    reader.close()
    assert market.fingerprint() == before


@needs_permissions
def test_read_only_directory_after_a_clean_shutdown(market: Market) -> None:
    """market 正常退出后留着 -wal / -shm：只读目录里照样能读到最后一条，且一个字节都不动。"""
    last_ms = market.start_writer().stop()["last_ms"]
    assert {p.name for p in market.folder.iterdir()} == {
        "market.db", "market.db-wal", "market.db-shm",
    }  # fmt: skip
    market.freeze()
    before = market.fingerprint()
    reader = _reader(market)
    _assert_consistent(reader.bars_1m("binance", "perp", "BTC", 0, FOREVER))
    assert reader.latest_bar_ms("binance", "perp", "BTC") == last_ms
    assert reader.health().ok
    reader.close()
    assert market.fingerprint() == before


@needs_permissions
def test_read_only_directory_without_the_side_files(market: Market) -> None:
    """只有主文件（刚从备份恢复、还没启动过 market）：降级并说明，market 起来后自动恢复。"""
    make_market_db(market.path, bars=[bar(T0 - MIN)])
    market.freeze()
    before = market.fingerprint()
    reader = _reader(market)
    assert reader.bars_1m("binance", "perp", "BTC", 0, FOREVER) == ()
    health = reader.health()
    assert health.ok is False
    assert "没有在运行" in (health.error or "")
    assert market.fingerprint() == before
    market.thaw()
    writer = market.start_writer()
    market.freeze()
    assert reader.latest_bar_ms("binance", "perp", "BTC") is not None
    assert reader.health().ok
    writer.stop()
    reader.close()


def test_reader_survives_writer_restarts(market: Market) -> None:
    """写方退出再起来：不丢数据，同一个读取器接着往下读。"""
    first = market.start_writer()
    reader = _reader(market)
    _follow(reader, 0.3, steps=1)
    last_ms = first.stop()["last_ms"]
    assert reader.latest_bar_ms("binance", "perp", "BTC") == last_ms
    second = market.start_writer(last_ms + MIN)
    _follow(reader, 0.5, steps=2)
    final_ms = second.stop()["last_ms"]
    assert final_ms > last_ms
    _assert_consistent(reader.bars_1m("binance", "perp", "BTC", 0, FOREVER))
    assert reader.latest_bar_ms("binance", "perp", "BTC") == final_ms
    reader.close()
