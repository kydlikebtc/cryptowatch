"""留给评分用的小时读数（规格 5.8）：每个 UTC 整点 18 条序列各一行，算不出来的写 null。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final

from chain.domain import MetricPoint
from chain.ports import OpsStore
from chain.runtime.tuning import HOUR_MS, floor_to
from common.logging import get_logger
from contract import CEX_VENUES, CexPositionsBlock, HlPositionsBlock
from contract.cex_positions import TILT_ROWS

__all__ = ["CEX_METRICS", "HL_METRICS", "HourlyMetrics", "cex_values", "hl_values"]

_log = get_logger(__name__)
_USD_PER_M: Final = 1e6
_TILT_KIND: Final = "top_position"

HL_METRICS: Final = (
    "hl.coverage_pct", "hl.tracked_usd", "hl.magnet_bias", "hl.magnet_up_usd", "hl.magnet_dn_usd",
    "hl.underwater_long_usd", "hl.underwater_short_usd", "hl.net_upnl_pct",
    "hl.smart_net_btc", "hl.whale_net_btc",
)  # fmt: skip
CEX_METRICS: Final = (
    *(f"cex.lots_long_btc:{venue}" for venue in CEX_VENUES),
    *(f"cex.lots_short_btc:{venue}" for venue in CEX_VENUES),
    # 只有公布大户持仓比的场所才有这条序列（Bybit 没有）。
    *(f"cex.tilt_z:{venue}" for venue in CEX_VENUES if (venue, _TILT_KIND) in TILT_ROWS),
)


def _usd(value_m: float | None) -> float | None:
    return None if value_m is None else value_m * _USD_PER_M


def _net_base(block: HlPositionsBlock, group: str) -> float | None:
    """群体的净持仓（多 − 空），按标记价折回币数量。

    普查期间只查到一部分地址，与四象限一样给 null；群体里一个有仓位的都没有时也给 null：分不清是
    「真的没有持仓」还是「画像还没做完」，写 0 会被当成净持仓恰好为零。
    """
    row = next(tag for tag in block.tags if tag.tag == group)
    if block.price is None or block.coverage.state == "census" or row.n == 0:
        return None
    return (row.long_usd_m - row.short_usd_m) * _USD_PER_M / block.price


def hl_values(block: HlPositionsBlock | None) -> Mapping[str, float | None]:
    """HL 的十条读数；没有块时全为 None。"""
    if block is None:
        return dict.fromkeys(HL_METRICS)
    magnet = None if block.liq_map is None else block.liq_map.magnet
    quads = {row.id: row.ntl_usd_m for row in block.quadrants or ()}
    return {
        "hl.coverage_pct": block.coverage.pct,
        "hl.tracked_usd": _usd(block.coverage.tracked_usd_m),
        "hl.magnet_bias": None if magnet is None else magnet.bias,
        "hl.magnet_up_usd": None if magnet is None else _usd(magnet.up_w_m),
        "hl.magnet_dn_usd": None if magnet is None else _usd(magnet.dn_w_m),
        "hl.underwater_long_usd": _usd(quads.get("long_underwater")),
        "hl.underwater_short_usd": _usd(quads.get("short_underwater")),
        "hl.net_upnl_pct": block.net_upnl_pct,
        "hl.smart_net_btc": _net_base(block, "smart"),
        "hl.whale_net_btc": _net_base(block, "whale"),
    }


def cex_values(block: CexPositionsBlock | None) -> Mapping[str, float | None]:
    """CEX 的八条读数；没有块时全为 None。"""
    values: dict[str, float | None] = dict.fromkeys(CEX_METRICS)
    if block is None:
        return values
    for batches in block.batches:
        if batches.lots is not None:
            values[f"cex.lots_long_btc:{batches.venue}"] = batches.lots.long_btc
            values[f"cex.lots_short_btc:{batches.venue}"] = batches.lots.short_btc
    for row in block.tilt.rows:
        if row.kind == _TILT_KIND:
            values[f"cex.tilt_z:{row.venue}"] = row.z
    return values


@dataclass(slots=True)
class HourlyMetrics:
    """每个整点写一次。

    整点后的第一轮就写；某一组的块这时还没有（刚启动、那一轮算失败）就等到 `grace_ms` 为止，
    仍没有才写 null。整点过后超过 `grace_ms` 才启动的进程不补写这个整点：那时的数值已经不是整点
    的读数，补上去就是未来函数；没有行 = 没采集。

    Attributes:
        versions: 指标名前缀（"hl" / "cex"）→ 规则版本。
    """

    store: OpsStore
    symbol: str
    versions: Mapping[str, str]
    grace_ms: int
    _done: frozenset[tuple[str, int]] = frozenset()
    _waiting: frozenset[tuple[str, int]] = frozenset()

    def record(
        self,
        now_ms: int,
        hl: HlPositionsBlock | None,
        cex: CexPositionsBlock | None,
        *,
        hl_enabled: bool = True,
    ) -> int:
        """写入该写的读数（同步，在线程里调用），返回新写入的行数。

        Raises:
            chain.errors.StorageError: 写库失败；下一轮会再试。
        """
        hour_ms = floor_to(now_ms, HOUR_MS)
        ready = {"hl": hl is not None or not hl_enabled, "cex": cex is not None}
        values = {"hl": hl_values(hl), "cex": cex_values(cex)}
        late = now_ms - hour_ms >= self.grace_ms
        write: list[tuple[str, int]] = []
        wait: list[tuple[str, int]] = []
        skip: list[tuple[str, int]] = []
        for group, is_ready in ready.items():
            key = (group, hour_ms)
            if key in self._done:
                continue
            if not late:
                (write if is_ready else wait).append(key)
            else:
                (write if key in self._waiting else skip).append(key)
        points = [
            MetricPoint(name, self.symbol, hour_ms, None if late else value, self.versions[group])
            for group, _ in write
            for name, value in values[group].items()
        ]
        written = self.store.insert_metric_points(points) if points else 0
        self._done = frozenset({*write, *skip, *(k for k in self._done if k[1] == hour_ms)})
        self._waiting = frozenset(wait)
        if points:
            nulls = [p.metric for p in points if p.value is None]
            _log.info("metric_hour_written", hour_ms=hour_ms, rows=written, nulls=nulls)
        if skip:
            _log.info("metric_hour_not_collected", hour_ms=hour_ms, groups=[g for g, _ in skip])
        return written
