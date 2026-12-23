"""双进程实测的写方：扮演行情服务，用它**真实的存储代码**持续写库（只作为独立进程运行）。

用法：`python market_writer.py <库路径> <起始分钟> <每批分钟数> <最长秒数>`

每批在一个事务里写 `batch` 根连续的 1 分钟条，
随后把上一批整批重写一遍（行情服务会回读修正最近的条）。
同一批的 `vol_base` 都等于该批的「代数」，读方据此判断有没有读到写了一半的事务。
就绪后输出一行 `ready`；从标准输入收到任意一行或到时间即停，输出一行 JSON 汇总后正常退出。
"""

from __future__ import annotations

import json
import select
import sqlite3
import sys
import time
from pathlib import Path

from market.domain import Bar1m, TradeBucket
from market.domain_p2 import LiqBucket
from market.storage.repo import MarketRepo, open_repo

MIN = 60_000
VENUES = ("binance", "bybit")
_PAUSE_S = 0.004


def write_batch(repo: MarketRepo, start_ms: int, batch: int, generation: int) -> None:
    """写一批：币安条自带买卖量，Bybit 条靠完整的成交流桶补。"""
    times = [start_ms + n * MIN for n in range(batch)]
    price, vol = 97_000.0 + generation % 500, float(generation)
    own = [
        Bar1m("binance", "perp", "BTC", ts, price, price + 9, price - 9, price, vol, vol, 0.0)
        for ts in times
    ]
    bare = [Bar1m("bybit", "perp", "BTC", ts, price, price, price, price, vol) for ts in times]
    repo.upsert_bars_1m([*own, *bare])
    repo.upsert_trade_buckets(
        [TradeBucket("bybit", "perp", "BTC", ts, vol, 1.0, 1, complete=True) for ts in times]
    )
    repo.upsert_liq_buckets(
        [LiqBucket("bybit", "BTC", ts, vol, vol, 1, complete=True, lower_bound=False)
         for ts in times]
    )  # fmt: skip


def open_checkpointer(path: Path) -> sqlite3.Connection:
    """单独一条做 checkpoint 的连接；启动时就打开并接上 WAL，此后目录改成只读也不受影响。"""
    raw = sqlite3.connect(path, isolation_level=None)
    raw.execute("SELECT COUNT(*) FROM liq_buckets").fetchall()
    return raw


def wal_state(path: Path, raw: sqlite3.Connection) -> dict[str, int]:
    """收工前做一次截断式 checkpoint：`busy = 1` 说明有读方长期占着旧快照。"""
    size = path.with_name(path.name + "-wal").stat().st_size
    busy, _pages, _moved = raw.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
    raw.close()
    return {"wal_bytes": size, "checkpoint_busy": int(busy)}


def main(argv: list[str]) -> None:
    path, start_ms, batch, seconds = Path(argv[1]), int(argv[2]), int(argv[3]), float(argv[4])
    repo = open_repo(f"sqlite:///{path}")
    checkpointer = open_checkpointer(path)
    deadline = time.monotonic() + seconds
    generation, cursor = 1, start_ms
    write_batch(repo, cursor, batch, generation)
    sys.stdout.write("ready\n")
    sys.stdout.flush()
    while time.monotonic() < deadline and not select.select([sys.stdin], [], [], _PAUSE_S)[0]:
        generation += 1
        write_batch(repo, cursor + batch * MIN, batch, generation)
        write_batch(repo, cursor, batch, generation + 1)
        generation += 1
        cursor += batch * MIN
    last_ms = cursor + (batch - 1) * MIN
    summary = {"generations": generation, "last_ms": last_ms, **wal_state(path, checkpointer)}
    repo.close()
    sys.stdout.write(json.dumps(summary) + "\n")


if __name__ == "__main__":
    main(sys.argv)
