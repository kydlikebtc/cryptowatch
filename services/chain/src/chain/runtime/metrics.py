"""留给评分用的小时读数（规格 5.8）：每个 UTC 整点 18 条序列各一行，算不出来的写 null。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final

from chain.domain import MetricPoint
from chain.ports import OpsStore
from chain.runtime.tuning import HOUR_MS, floor_to
from common.logging import get_logger
from contract import CEX_VENUES, CexPositionsBlock, CexVenue, HlPositionsBlock
from contract.cex_positions import TILT_ROWS

__all__ = [
    "CEX_METRICS",
    "HL_METRICS",
    "LOTS_BASIS",
    "HourlyMetrics",
    "cex_values",
    "hl_values",
]

_log = get_logger(__name__)
_USD_PER_M: Final = 1e6
_TILT_KIND: Final = "top_position"

HL_METRICS: Final = (
    "hl.coverage_pct", "hl.tracked_usd", "hl.magnet_bias", "hl.magnet_up_usd", "hl.magnet_dn_usd",
    "hl.underwater_long_usd", "hl.underwater_short_usd", "hl.net_upnl_pct",
    "hl.smart_net_btc", "hl.whale_net_btc",
)  # fmt: skip
_TILT_METRICS: Final = tuple(
    # 只有公布大户持仓比的场所才有这条序列（Bybit 没有）。
    f"cex.tilt_z:{venue}"
    for venue in CEX_VENUES
    if (venue, _TILT_KIND) in TILT_ROWS
)
CEX_METRICS: Final = (
    *(f"cex.lots_long_btc:{venue}" for venue in CEX_VENUES),
    *(f"cex.lots_short_btc:{venue}" for venue in CEX_VENUES),
    *_TILT_METRICS,
)
LOTS_BASIS: Final = "lots-at-hour"
"""批次读数（`cex.lots_*`）的 `rule_version` 后缀：数值是该整点收盘时的批次。

没有后缀的旧行多数滞后一小时（记的是上一个整点的状态），不回写；读这张表时按版本分段。
"""


def _lots_metrics(venue: CexVenue) -> tuple[str, str]:
    return f"cex.lots_long_btc:{venue}", f"cex.lots_short_btc:{venue}"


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
            long_name, short_name = _lots_metrics(batches.venue)
            values |= {long_name: batches.lots.long_btc, short_name: batches.lots.short_btc}
    for row in block.tilt.rows:
        if row.kind == _TILT_KIND:
            values[f"cex.tilt_z:{row.venue}"] = row.z
    return values


@dataclass(frozen=True, slots=True)
class _Group:
    """同时写的几条序列。

    Attributes:
        name: 记账用的组名，例："hl"、"cex_tilt"、"cex_lots:okx"。
        ready: 这一轮拿得到数了。
        grace_ms: 整点后最多等多久。
        settled: 数值本来就停在那个整点（批次状态）：等过了宽限才到也照写。其余读数是「此刻的」，
            晚了就不再是整点的数，只能写 null。
        cursor_ms: 批次游标，只用于日志；与批次无关的组为 None。
    """

    name: str
    values: Mapping[str, float | None]
    version: str
    ready: bool
    grace_ms: int
    settled: bool = False
    cursor_ms: int | None = None


@dataclass(slots=True)
class HourlyMetrics:
    """每个整点每条序列写一次，分组各写各的。

    - `hl` 与 `cex_tilt`：整点后的第一轮就写；块这时还没有（刚启动、那一轮算失败）就等到 `grace_ms`
      为止，仍没有才写 null。
    - `cex_lots:<场所>`：批次要等收盘数据到齐才推进，整点刚过时块里还是上一小时的状态，所以等这一所
      的游标走到该整点才写；等过 `lots_grace_ms` 就写 null。一所断更不拖累别的所。

    整点过后超过宽限才启动的进程不补写这个整点：没有行 = 没采集。

    Attributes:
        versions: 指标名前缀（"hl" / "cex"）→ 规则版本；批次读数另带后缀，见 `LOTS_BASIS`。
    """

    store: OpsStore
    symbol: str
    versions: Mapping[str, str]
    grace_ms: int
    lots_grace_ms: int
    _done: frozenset[tuple[str, int]] = frozenset()
    _waiting: frozenset[tuple[str, int]] = frozenset()

    def record(
        self,
        now_ms: int,
        hl: HlPositionsBlock | None,
        cex: CexPositionsBlock | None,
        *,
        cursors: Mapping[CexVenue, int],
        hl_enabled: bool = True,
    ) -> int:
        """写入该写的读数（同步，在线程里调用），返回新写入的行数。

        Args:
            cursors: 与 `cex` 同一次推进得到的批次游标；还没有状态的场所不在里面。

        Raises:
            chain.errors.StorageError: 写库失败；下一轮会再试。
        """
        hour_ms = floor_to(now_ms, HOUR_MS)
        write: list[tuple[_Group, bool]] = []  # （组，数值能不能用）
        wait: list[str] = []
        skip: list[str] = []
        for group in self._groups(hour_ms, hl, cex, cursors, hl_enabled=hl_enabled):
            key = (group.name, hour_ms)
            late = now_ms - hour_ms >= group.grace_ms
            if key in self._done:
                continue
            if late and key not in self._waiting:
                skip.append(group.name)
            elif late or group.ready:
                write.append((group, group.ready and (group.settled or not late)))
            else:
                wait.append(group.name)
        written = self._write(hour_ms, write)
        closed = (*(group.name for group, _ in write), *skip)
        self._done = frozenset(
            {*((name, hour_ms) for name in closed), *(k for k in self._done if k[1] == hour_ms)}
        )
        self._waiting = frozenset((name, hour_ms) for name in wait)
        self._log_round(hour_ms, written, write, wait, skip)
        return written

    def _groups(
        self,
        hour_ms: int,
        hl: HlPositionsBlock | None,
        cex: CexPositionsBlock | None,
        cursors: Mapping[CexVenue, int],
        *,
        hl_enabled: bool,
    ) -> tuple[_Group, ...]:
        cex_all, version = cex_values(cex), self.versions["cex"]
        disabled = {b.venue for b in cex.batches if b.state == "disabled"} if cex else set()
        lots = tuple(
            _Group(
                name=f"cex_lots:{venue}",
                values={name: cex_all[name] for name in _lots_metrics(venue)},
                version=f"{version}+{LOTS_BASIS}",
                ready=cex is not None and (venue in disabled or cursors.get(venue, 0) >= hour_ms),
                grace_ms=self.lots_grace_ms,
                settled=True,
                cursor_ms=cursors.get(venue, 0),
            )
            for venue in CEX_VENUES
        )
        tilt = {name: cex_all[name] for name in _TILT_METRICS}
        return (
            _Group("hl", hl_values(hl), self.versions["hl"], hl is not None or not hl_enabled,
                   self.grace_ms),
            _Group("cex_tilt", tilt, version, cex is not None, self.grace_ms),
            *lots,
        )  # fmt: skip

    def _write(self, hour_ms: int, groups: Sequence[tuple[_Group, bool]]) -> int:
        points = [
            MetricPoint(name, self.symbol, hour_ms, value if usable else None, group.version)
            for group, usable in groups
            for name, value in group.values.items()
        ]
        return self.store.insert_metric_points(points) if points else 0

    @staticmethod
    def _log_round(
        hour_ms: int,
        written: int,
        groups: Sequence[tuple[_Group, bool]],
        wait: Sequence[str],
        skip: Sequence[str],
    ) -> None:
        for group, usable in groups:
            if group.cursor_ms is not None and not usable:
                _log.warning(
                    "metric_lots_timed_out", venue=group.name.partition(":")[2], hour_ms=hour_ms,
                    cursor_ms=group.cursor_ms, grace_ms=group.grace_ms,
                )  # fmt: skip
        if groups:
            nulls = [
                n for g, usable in groups for n, v in g.values.items() if not usable or v is None
            ]
            _log.info(
                "metric_hour_written", hour_ms=hour_ms, rows=written,
                groups=[group.name for group, _ in groups], waiting=list(wait), nulls=nulls,
            )  # fmt: skip
        if skip:
            _log.info("metric_hour_not_collected", hour_ms=hour_ms, groups=list(skip))
