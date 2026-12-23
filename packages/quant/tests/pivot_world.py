"""疑似拐点测试的造数工具：一段 4H 行情、OI、强平、P2 序列与一格面板，以及整体镜像。"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Final

from quant.asof import AsOf
from quant.factors.panel import PanelRow
from quant.factors.spec import FactorValue, Reason
from quant.pivots.conditions import CONDITION_IDS, ConditionId, ConditionValue, evaluate_conditions
from quant.pivots.models import PivotRules, load_pivot_rules
from quant.pivots.truth import PivotKind, PivotRow
from quant.series import DAY_MS, HOUR_MS, MINUTE_MS, Bar, Point

from .fakes import FakeReader

H4: Final = 4 * HOUR_MS
T: Final = 5_000 * H4
"""被判定的那根 4H 条的收盘时刻。"""
BAR_MS: Final = T - H4
PERP_4H: Final = ("binance", "perp", "4h")
OI: Final = "oi_base:bybit"
LIQ: Final = tuple(
    f"liq_{side}_usd:{venue}" for venue in ("binance", "bybit") for side in ("long", "short")
)
DIV: Final = "p2.div.active_dir"
EDGE: Final = "p2.range4h.edge_dist_atr"
RULES: Final[PivotRules] = load_pivot_rules()
MIRROR_AXIS: Final = 200.0


def candle(
    k: int,
    *,
    open_: float = 100.0,
    close: float = 100.0,
    high: float = 101.0,
    low: float = 99.0,
    vol: float = 10.0,
    net: float | None = 0.0,
    coverage: float = 1.0,
    end_ms: int = T,
) -> Bar:
    """距 `end_ms` 第 k 根 4H 条（1 为最后一根）。"""
    open_ms = end_ms - k * H4
    return Bar(
        open_ms=open_ms,
        close_ms=open_ms + H4,
        open=open_,
        high=high,
        low=low,
        close=close,
        vol_base=vol,
        buy_base=None if net is None else (vol + net) / 2,
        sell_base=None if net is None else (vol - net) / 2,
        coverage=coverage,
    )


def point(ts_ms: int, value: float, avail_ms: int | None = None) -> Point:
    return Point(ts_ms, ts_ms if avail_ms is None else avail_ms, value, None)


def flat_bars(last: Bar, count: int = 260) -> tuple[Bar, ...]:
    """前面全是平的，最后一根换成 `last`。"""
    return (*(candle(k) for k in range(count, 1, -1)), last)


def oi_points(change: Callable[[int], float], cells: int = 200) -> tuple[Point, ...]:
    """每个正式格一个点；`change(k)` 是距 T 第 k 格（0 为 T）相对前一格的变化，小数。"""
    level, out = 1_000.0, []
    for k in range(cells, -1, -1):
        level *= 1 + change(k)
        out.append(point(T - k * H4 - 3 * MINUTE_MS, level))
    return tuple(out)


def liq_points(
    recent: float, base: float, *, days: int = 7, skip: int = 0, end_ms: int = T
) -> tuple[Point, ...]:
    """每分钟一个点：最近 4 小时每分钟 `recent` 美元，之前 `days` 天每分钟 `base` 美元。"""
    minutes = 240 + days * 24 * 60
    return tuple(
        point(end_ms - (k + 1) * MINUTE_MS, recent if k < 240 else base, end_ms - k * MINUTE_MS)
        for k in range(minutes - 1, skip - 1, -1)
    )


def factor(
    factor_id: str, *, raw: float | None = 1.0, norm: float | None, reason: Reason | None = None
) -> FactorValue:
    return FactorValue(factor_id, 1, T, True, raw, None, norm, 1.0, 100, 0.0, reason, T)


def panel(**norms: float) -> PanelRow:
    """面板的一格；`P_basis_z30` 传的是 z（raw），其余传 norm。"""
    values = tuple(
        factor(name, raw=value, norm=max(-1.0, min(1.0, value / 3)))
        if name == "P_basis_z30"
        else factor(name, norm=value)
        for name, value in norms.items()
    )
    return PanelRow("BTC", T, True, "factors-v1", values)


@dataclass(frozen=True)
class World:
    """一次判定需要的全部输入。"""

    bars: Sequence[Bar]
    points: Mapping[str, Sequence[Point]] = field(default_factory=dict)
    row: PanelRow | None = None

    def reader(self) -> FakeReader:
        return FakeReader("BTC", {PERP_4H: tuple(self.bars)}, dict(self.points))

    def evaluate(
        self, kind: PivotKind = "high", rules: PivotRules = RULES
    ) -> dict[ConditionId, ConditionValue]:
        reader = AsOf(self.reader(), T, strict=True)
        out = evaluate_conditions(reader, BAR_MS, kind, self.row, rules)
        assert tuple(c.id for c in out) == CONDITION_IDS
        return {c.id: c for c in out}


def top_world() -> World:
    """高点一侧 12 个条件全部成立的行情。"""
    last = candle(1, open_=101.0, close=101.5, high=104.0, low=100.5, vol=40.0, net=-8.0)
    points = {
        OI: oi_points(lambda k: -0.05 if k == 0 else 0.001 * (-1) ** k),
        "liq_long_usd:binance": liq_points(10.0, 50.0),
        "liq_short_usd:binance": liq_points(900.0, 50.0),
        "liq_long_usd:bybit": liq_points(10.0, 50.0),
        "liq_short_usd:bybit": liq_points(900.0, 50.0),
        DIV: (point(T, -1.0),),
        EDGE: (point(T, 0.1),),
    }
    row = panel(F_zspot_4h=-0.6, P_funding_8h=0.9, P_basis_z30=2.4, O_dvol_chg_24h=0.8)
    return World(flat_bars(last), points, row)


def _flip_bar(b: Bar) -> Bar:
    return replace(b, open=MIRROR_AXIS - b.open, close=MIRROR_AXIS - b.close,
                   high=MIRROR_AXIS - b.low, low=MIRROR_AXIS - b.high,
                   buy_base=b.sell_base, sell_base=b.buy_base)  # fmt: skip


def _flip_factor(value: FactorValue) -> FactorValue:
    if value.factor_id == "O_dvol_chg_24h":
        return value
    return replace(value, raw=None if value.raw is None else -value.raw,
                   norm=None if value.norm is None else -value.norm)  # fmt: skip


def mirrored(world: World) -> World:
    """价格上下翻转、买卖互换、多空强平互换；两侧相同的读数（OI、DVOL、结构距离）不动。"""
    swap = {n: n.replace("_long_", "_#_").replace("_short_", "_long_").replace("_#_", "_short_")
            for n in LIQ}  # fmt: skip
    points = {
        swap.get(name, name): tuple(
            replace(p, value=-p.value) if name == DIV and p.value is not None else p for p in series
        )
        for name, series in world.points.items()
    }
    row = world.row
    if row is not None:
        row = replace(row, values=tuple(map(_flip_factor, row.values)))
    return World(tuple(map(_flip_bar, world.bars)), points, row)


def condition_values(
    hits: Sequence[str] = (), missing: Sequence[str] = (), *, gate: bool | None = True
) -> tuple[ConditionValue, ...]:
    """12 个条件的取值：`hits` 命中、`missing` 不可用，其余未命中；`gate` 是 X1。"""

    def one(cid: ConditionId) -> ConditionValue:
        if cid in missing or (cid == "X1" and gate is None):
            return ConditionValue(cid, None, None, "no_data")
        return ConditionValue(cid, bool(gate) if cid == "X1" else cid in hits, 1.0, None)

    return tuple(one(cid) for cid in CONDITION_IDS)


def sample_row(
    index: int,
    hits: Sequence[str] = (),
    *,
    pivot: bool | None = True,
    kind: PivotKind = "high",
    missing: Sequence[str] = (),
    delay_bars: int = 3,
) -> PivotRow:
    """第 `index` 根 4H 条的样本行；`delay_bars` 根之后决出。"""
    bar_ms = index * H4
    decided = None if pivot is None else bar_ms + (1 + delay_bars) * H4
    return PivotRow(bar_ms, kind, condition_values(hits, missing), pivot, decided)


WEEK: Final = 7 * DAY_MS
MONDAY: Final = 4 * DAY_MS + 200 * WEEK
"""某个周一 00:00 UTC。"""
