"""结构口径对照：同一段历史，四处口径开关逐档各回放一遍，把差别摆出来供拍板。

`python -m market.runtime.structure_compare --bars <导出目录> [--out <文件>] [--jobs N]`，
只要开发区一节时加 `--no-recent`。

- **开发区**：`research export bars` 的导出目录，截止登记过的开发区终点（2025-07-31 12:00 UTC）。
  越过终点的导出整份拒收。推荐值只看这一段。
- **本机近期数据**：行情库里现有的那一段，打开来读。只作近况列示，不检验、不参与判断。

两段分开列，永不合并。结果写到标准输出（Markdown），`--out` 另存一份 JSON；同一份输入的输出逐字节
相同，进程数不影响结果。不写行情、不发布、不推送。退出码：0 成功；1 数据不合用或回放失败；2 配置或
参数写错。
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections.abc import Callable, Sequence
from contextlib import closing
from pathlib import Path
from typing import Final

from sqlalchemy.engine import make_url

from common.clock import Clock, SystemClock
from common.logging import configure, get_logger
from market.config import ConfigError, Settings, load_settings
from market.p4._exchange_io import ExchangeFileError
from market.ports import Store
from market.rules import RulesError
from market.runtime._structure_report import Section, payload, render
from market.runtime._structure_sections import CompareError, Setup, compare_dev, compare_recent
from market.runtime.tuning import Tuning
from market.runtime.wiring import load_p2_rules
from market.storage import StorageError
from market.storage.migrate import SCHEMA_VERSION
from market.storage.repo import open_repo
from quant.outcomes import load_outcome_rules
from quant.rules import RulesError as QuantRulesError

__all__ = ["main"]

_log = get_logger("market.structure_compare")
EXIT_OK: Final = 0
EXIT_FAILED: Final = 1
EXIT_CONFIG: Final = 2
_DEFAULT_JOBS: Final = 3
_MAX_JOBS: Final = 16


def _jobs(text: str) -> int:
    value = int(text)
    if not 1 <= value <= _MAX_JOBS:
        raise argparse.ArgumentTypeError(f"并行进程数须在 1 – {_MAX_JOBS}")
    return value


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m market.runtime.structure_compare",
        description="四处结构口径开关逐档回放对照（只读，不发布、不推送、不写库）",
    )
    parser.add_argument(
        "--bars", type=Path, default=None,
        help="`research export bars --to 2025-07-31T12:00` 的导出目录；不给就只列本机近期数据",
    )  # fmt: skip
    parser.add_argument("--out", type=Path, default=None, help="另存一份 JSON 到这个文件")
    parser.add_argument(
        "--jobs", type=_jobs, default=_DEFAULT_JOBS,
        help=f"开发区并行几个进程，缺省 {_DEFAULT_JOBS}；每个约占 300 MB 内存",
    )  # fmt: skip
    parser.add_argument("--no-recent", action="store_true", help="不列本机近期数据")
    return parser


def _setup(settings: Settings) -> Setup:
    rules = load_p2_rules(settings)
    return Setup(rules.structure, rules.sentinels, load_outcome_rules(), settings.symbol, Tuning())


def _file_version(path: Path) -> int:
    """只读打开库文件，看一眼它的表结构版本；一个字节也不写。"""
    try:
        with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as conn:
            return int(conn.execute("PRAGMA user_version").fetchone()[0])
    except sqlite3.Error as exc:
        raise CompareError(f"行情库读不了: {type(exc).__name__}: {exc}") from exc


def _open(db_url: str) -> Store:
    """打开行情库来读。

    两种情况先拦下来，因为 `open_repo` 会改动文件：库文件不存在时它会凭空建一个空库；表结构版本
    落后时它会就地升级（升级归行情服务自己启动时做，不该由一条对照命令顺手做掉）。
    """
    url = make_url(db_url)
    if url.get_backend_name() == "sqlite" and url.database:
        path = Path(url.database)
        if not path.is_file():
            raise CompareError("MARKET_DB_URL 指向的行情库文件不存在；只看开发区请加 --no-recent")
        found = _file_version(path)
        if found < SCHEMA_VERSION:
            raise CompareError(
                f"行情库的表结构版本是 {found}，本程序要 {SCHEMA_VERSION}；对照不替它升级，"
                "请先启动一次新版行情服务，或加 --no-recent 只看开发区"
            )
    return open_repo(db_url, require_write=False)


def _sections(args: argparse.Namespace, settings: Settings, setup: Setup, clock: Clock
) -> tuple[Section, ...]:  # fmt: skip
    """开发区在前。先做近期一节：它只要几十秒，库有问题能立刻看到，不必等开发区跑完。"""
    recent: tuple[Section, ...] = ()
    if not args.no_recent:
        store = _open(settings.db_url)
        try:
            recent = (compare_recent(store, setup, clock.now_ms()),)
        finally:
            store.close()
    if args.bars is None:
        return recent
    return (compare_dev(args.bars, setup, args.jobs), *recent)


def _run(args: argparse.Namespace, clock: Clock, write: Callable[[str], object]) -> None:
    settings = load_settings()
    setup = _setup(settings)
    sections = _sections(args, settings, setup, clock)
    write(render(sections, setup.versions))
    if args.out is not None:
        body = payload(sections, setup.versions)
        text = json.dumps(body, ensure_ascii=False, sort_keys=True, indent=1)
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text + "\n", encoding="utf-8")
    _log.info("structure_compare_done", sections=[section.kind for section in sections],
              advice={a.switch: a.value for s in sections for a in s.advice})  # fmt: skip


def main(argv: Sequence[str] | None = None, *, clock: Clock | None = None) -> int:
    """命令行入口；返回退出码。"""
    parser = _parser()
    args = parser.parse_args(argv)
    if args.bars is None and args.no_recent:
        parser.error("--no-recent 时必须给 --bars，否则没有东西可列")
    configure("market")
    try:
        _run(args, clock or SystemClock(), sys.stdout.write)
    except (ConfigError, RulesError, QuantRulesError) as exc:
        _log.error("config_error", error=str(exc))
        return EXIT_CONFIG
    except (CompareError, ExchangeFileError, StorageError, OSError) as exc:
        _log.error("structure_compare_failed", error=str(exc))
        return EXIT_FAILED
    except Exception:
        _log.exception("structure_compare_crashed")
        return EXIT_FAILED
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
