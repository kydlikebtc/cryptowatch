"""端到端用例的造数脚本：把 P4 的四个块（score、sentinel_stats、pivots、macro）发到本地中继。

`python publish_p4.py <契约夹具目录> [--age-s 秒] [--mirror-score]`

样例的读取与平移复用 `ops/seed-p4.py`（`make seed-p4`），这里只多两件回放用例要的事：

- `--age-s` 把生成时刻倒退若干秒：归档按生成时刻存放，这样就能造出「过去某一刻」的快照；
- `--mirror-score` 把线上分数正负对调，页面上一眼认得出看到的是哪一份。

写入口地址与密钥从环境变量 `RELAY_INGEST_URL` / `RELAY_INGEST_SECRET` 读（由 e2e/stack.ts 生成）。
"""

from __future__ import annotations

import argparse
import asyncio
import importlib.util
import sys
from collections.abc import Sequence
from pathlib import Path
from types import ModuleType
from typing import Any, Final

from common.clock import SystemClock
from common.logging import configure, get_logger
from contract import BlockEnvelope, build_envelope
from market.config import load_settings
from market.runtime.wiring import build_http_client, build_publisher

_log = get_logger("e2e.publish_p4")
_SEEDER: Final = Path(__file__).resolve().parents[2] / "ops" / "seed-p4.py"
_MIRROR: Final = {
    "strong_bull": ("strong_bear", "强空"),
    "bull": ("bear", "偏空"),
    "neutral": ("neutral", "中性"),
    "bear": ("bull", "偏多"),
    "strong_bear": ("strong_bull", "强多"),
}


def _load_seeder() -> ModuleType:
    """文件名里有连字符，不能直接 import。"""
    spec = importlib.util.spec_from_file_location("seed_p4", _SEEDER)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"加载不了 {_SEEDER}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _mirrored(envelope: BlockEnvelope[Any]) -> BlockEnvelope[Any]:
    """线上分数正负对调；别的块与没有分数的评分块原样返回。"""
    if envelope.block != "score" or envelope.payload.live.score is None:
        return envelope
    live = envelope.payload.live
    band, label = _MIRROR[live.band]
    live = live.model_copy(update={"score": -live.score, "band": band, "band_label": label})
    return build_envelope(
        envelope.block,
        envelope.payload.model_copy(update={"live": live}),
        generated_ms=envelope.generated_ms,
        cadence_s=envelope.cadence_s,
    )


async def _publish(envelopes: Sequence[BlockEnvelope[Any]]) -> bool:
    settings = load_settings()
    async with build_http_client(settings) as client:
        publisher = build_publisher(settings, client, SystemClock())
        return await publisher.publish_all(envelopes)


def main() -> int:
    parser = argparse.ArgumentParser(description="把 P4 的四个样例块发到本地中继")
    parser.add_argument("fixtures", type=Path)
    parser.add_argument("--age-s", type=int, default=0)
    parser.add_argument("--mirror-score", action="store_true")
    args = parser.parse_args()
    configure("e2e")
    seeder = _load_seeder()
    now_ms = SystemClock().now_ms() - args.age_s * 1000
    envelopes = seeder.restamp_all(seeder.load_envelopes(args.fixtures), now_ms)
    if args.mirror_score:
        envelopes = tuple(_mirrored(envelope) for envelope in envelopes)
    ok = asyncio.run(_publish(envelopes))
    _log.info("p4_blocks_published", ok=ok, age_s=args.age_s, mirrored=args.mirror_score)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
