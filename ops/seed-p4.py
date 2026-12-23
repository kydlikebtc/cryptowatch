#!/usr/bin/env python3
"""把 P4 的四个块（两个新块、两个升级后的块）的契约样例灌进本地中继，供前端联调。

用法（在仓库根，先起中继）：python ops/seed-p4.py [--fixtures tests/fixtures/contract]
平时用 `make seed-p4`，它会先导出本地环境变量文件里的 RELAY_INGEST_URL 与 RELAY_INGEST_SECRET。

与 `python -m market replay` 的区别：那边灌九个终端块、把时刻平移到「此刻」；这里的块带正式格
（UTC 0 / 4 / 8 / … 点）与日历，只能按 4 小时的整数倍平移，否则评分的时刻会落在不存在的格上。
pivots 与 macro 用内容齐全的那份样例（夹具目录下的 p4/），会盖掉 `make seed` 灌的「未接入」形态。

不连任何外部数据源。退出码：0 全部发布成功；1 夹具不可用或有块没发出去；2 参数或配置错误。
日志：一行一个 JSON，写到标准错误。
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Final

from common.clock import Clock, SystemClock
from common.logging import configure, get_logger
from contract import BLOCK_SPECS, BlockEnvelope, ContractError, build_envelope, parse_envelope
from market.config import ConfigError, load_settings
from market.runtime.wiring import build_http_client, build_publisher
from publish import Publisher

_log = get_logger("seed-p4")

SAMPLES: Final = (
    ("score", "score.envelope.json"),
    ("sentinel_stats", "sentinel_stats.envelope.json"),
    ("pivots", "p4/pivots.envelope.json"),
    ("macro", "p4/macro.envelope.json"),
)
"""（块名, 相对夹具目录的路径），按这个顺序发布。"""
DEFAULT_FIXTURES: Final = Path("tests/fixtures/contract")
GRID_MS: Final = 4 * 3_600_000
EXIT_OK: Final = 0
EXIT_FAILED: Final = 1
EXIT_CONFIG: Final = 2


class SeedError(Exception):
    """夹具缺失或不符合契约。"""


def load_envelopes(fixtures: Path) -> tuple[BlockEnvelope[Any], ...]:
    """读取并完整校验四个样例。

    Raises:
        SeedError: 某个文件读不到或不符合契约；消息里有块名与路径。
    """
    envelopes: tuple[BlockEnvelope[Any], ...] = ()
    for block, name in SAMPLES:
        path = fixtures / name
        try:
            envelopes = (*envelopes, parse_envelope(block, path.read_bytes()))
        except OSError as exc:
            raise SeedError(f"读不到 {block} 的样例 {path}: {type(exc).__name__}") from exc
        except ContractError as exc:
            raise SeedError(f"{block} 的样例 {path} 不符合契约: {exc}") from exc
    return envelopes


def _is_moment(key: str, value: object) -> bool:
    # 这四个块里以 _ms 结尾的整数都是时刻，没有时长。
    return (key == "ms" or key.endswith("_ms")) and isinstance(value, int)


def _shifted(value: Any, delta_ms: int) -> Any:
    """返回把全部时刻平移 `delta_ms` 之后的新结构（不改入参）。"""
    if isinstance(value, dict):
        return {
            key: item + delta_ms if _is_moment(key, item) else _shifted(item, delta_ms)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_shifted(item, delta_ms) for item in value]
    return value


def restamp_all(
    envelopes: Sequence[BlockEnvelope[Any]], now_ms: int
) -> tuple[BlockEnvelope[Any], ...]:
    """信封的生成时刻改成 `now_ms`，内容里的时刻按 4 小时的整数倍向前平移；重算内容哈希。"""

    def restamp(envelope: BlockEnvelope[Any]) -> BlockEnvelope[Any]:
        delta_ms = (now_ms - envelope.generated_ms) // GRID_MS * GRID_MS
        shifted = _shifted(envelope.payload.model_dump(mode="json", by_alias=True), delta_ms)
        payload = BLOCK_SPECS[envelope.block].payload_type.model_validate(shifted)
        return build_envelope(
            envelope.block, payload, generated_ms=now_ms, cadence_s=envelope.cadence_s
        )

    return tuple(restamp(envelope) for envelope in envelopes)


async def seed(fixtures: Path, publisher: Publisher, clock: Clock) -> bool:
    """平移并发布四个块；全部成功返回 True。

    Raises:
        SeedError: 夹具不可用（此时什么都不发）。
    """
    envelopes = restamp_all(load_envelopes(fixtures), clock.now_ms())
    published = await publisher.publish_all(envelopes)
    _log.info(
        "seed_done",
        fixtures=str(fixtures),
        blocks=[envelope.block for envelope in envelopes],
        published=published,
    )
    return published


async def _run(fixtures: Path) -> bool:
    settings = load_settings()
    clock = SystemClock()
    async with build_http_client(settings) as client:
        return await seed(fixtures, build_publisher(settings, client, clock), clock)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="seed-p4", description="把 P4 的四个样例块灌进本地中继")
    parser.add_argument("--fixtures", type=Path, default=DEFAULT_FIXTURES, help="契约样例目录")
    args = parser.parse_args(argv)
    configure("seed-p4")
    try:
        return EXIT_OK if asyncio.run(_run(args.fixtures)) else EXIT_FAILED
    except ConfigError as exc:
        _log.error("config_error", error=str(exc))
        return EXIT_CONFIG
    except SeedError as exc:
        _log.error("fixtures_unusable", error=str(exc))
        return EXIT_FAILED


if __name__ == "__main__":
    sys.exit(main())
