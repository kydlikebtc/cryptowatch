"""从原始快照归档取回某个时刻的数据：`python -m market.raw_replay --at <UTC 时刻>`。

- 缺省：用那一刻存下的期权链重算期权块，JSON 打到标准输出。规则没变过时与当时发布的逐值一致；变过就
  是「用现在的规则重看当时的期权链」，会在日志里说明。
- `--book binance|coinbase`：改为输出那一刻的现货订单簿。

只读归档库，不碰行情库，不发布。退出码：0 成功；1 那个时刻之前没有归档，或读不出来。
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

from sqlalchemy.engine import make_url

from common.logging import configure, get_logger
from market.rules import RulesError, load_rules
from market.runtime.raw_archive import book_key, chain_key, rebuild_options, restore_book
from market.storage import StorageError
from market.storage.raw import RawArchive

__all__ = ["main"]

_log = get_logger("market.raw_replay")
_DEFAULT_DB: Final = "sqlite:///data/market_raw.db"


def _moment(text: str) -> int:
    """ISO 时刻 → 毫秒；没写时区按 UTC。"""
    value = datetime.fromisoformat(text)
    aware = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    return int(aware.timestamp() * 1000)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m market.raw_replay", description=__doc__)
    parser.add_argument("--at", required=True, type=_moment, help="UTC 时刻，如 2026-12-25T03:00")
    parser.add_argument("--db", default=_DEFAULT_DB, help="归档库地址")
    parser.add_argument("--symbol", default="BTC")
    parser.add_argument("--book", choices=("binance", "coinbase"), help="改为输出这一家的订单簿")
    parser.add_argument("--rules", type=Path, default=None, help="规则文件，缺省用包内的")
    return parser


def _read(args: argparse.Namespace) -> str | None:
    database = make_url(args.db).database
    if not database or not Path(database).is_file():
        raise StorageError(f"归档库不存在: {database}")
    archive = RawArchive(args.db)
    try:
        key = chain_key(args.symbol) if args.book is None else book_key(args.book, args.symbol)
        snapshot = archive.load(key, args.at)
    finally:
        archive.close()
    if snapshot is None:
        _log.error("raw_snapshot_missing", kind=key.kind, venue=key.venue, at_ms=args.at)
        return None
    _log.info(
        "raw_snapshot_loaded", kind=key.kind, venue=key.venue, ts_ms=snapshot.ts_ms,
        saved_ms=snapshot.saved_ms, source=snapshot.source,
    )  # fmt: skip
    if args.book is not None:
        return json.dumps(asdict(restore_book(snapshot)), ensure_ascii=False)
    return rebuild_options(snapshot, load_rules(args.rules)).model_dump_json()


def main(argv: Sequence[str] | None = None) -> int:
    configure("market")
    try:
        text = _read(_parser().parse_args(argv))
    except (StorageError, RulesError) as exc:
        _log.error("raw_replay_failed", error=str(exc))
        return 1
    if text is None:
        return 1
    sys.stdout.write(text + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
