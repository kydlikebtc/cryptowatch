"""夹具生成脚本：`uv run python -m contract.samples [--out DIR]`。"""

from __future__ import annotations

import argparse
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Final

from common.logging import configure, get_logger
from contract.envelope import BlockEnvelope, canonical_json, dump_envelope
from contract.samples.builder import build_core_envelope, build_squeeze_envelope
from contract.samples.chain import build_p3_envelopes
from contract.samples.terminal import (
    build_p2_envelopes,
    build_price_tick,
    build_terminal_envelopes,
)

_log = get_logger(__name__)

PRICE_TICK_FIXTURE: Final = "price.tick.json"
DEFAULT_FIXTURES_DIR: Final = (
    Path(__file__).resolve().parents[5] / "tests" / "fixtures" / "contract"
)


def build_all_envelopes() -> tuple[BlockEnvelope[Any], ...]:
    """全部样例信封：P0 的 squeeze / core，P1 的六个块，P2 的三个块，P3 的六个块。"""
    return (
        build_squeeze_envelope(),
        build_core_envelope(),
        *build_terminal_envelopes(),
        *build_p2_envelopes(),
        *build_p3_envelopes(),
    )


def write_fixtures(out_dir: Path) -> list[Path]:
    """把全部样例信封与样例实时价写成便于阅读的 JSON（缩进 2、保留中文），返回写出的路径。

    Raises:
        OSError: 目录无法创建或文件无法写入。
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for envelope in build_all_envelopes():
        path = out_dir / f"{envelope.block}.envelope.json"
        data = json.loads(dump_envelope(envelope))
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        _log.info(
            "fixture_written",
            path=str(path),
            block=envelope.block,
            content_hash=envelope.content_hash,
        )
        written.append(path)
    tick_path = out_dir / PRICE_TICK_FIXTURE
    tick = json.loads(canonical_json(build_price_tick()))
    tick_path.write_text(json.dumps(tick, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    _log.info("fixture_written", path=str(tick_path), block="price")
    written.append(tick_path)
    return written


def main(argv: Sequence[str] | None = None) -> int:
    """命令行入口；成功返回 0，写盘失败返回 1。"""
    parser = argparse.ArgumentParser(description="生成契约样例夹具")
    parser.add_argument("--out", type=Path, default=DEFAULT_FIXTURES_DIR, help="输出目录")
    args = parser.parse_args(argv)
    configure("contract")
    try:
        written = write_fixtures(args.out)
    except OSError as exc:
        _log.error("fixture_write_failed", out_dir=str(args.out), error=str(exc))
        return 1
    _log.info("fixtures_done", out_dir=str(args.out), files=len(written))
    return 0
