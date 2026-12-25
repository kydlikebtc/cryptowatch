"""历史回放里按时刻取的三类输入：基差、强平桶、各交割日的痛点与持仓（P6 规格 2.4）。

线上这些来自 P1 当轮算好的块与库；回放时库里有原始数据，按同一套函数重算：

- 基差：当时有效期内最新的价格快照，配近 30 日的标记价与现货收盘，交给 P1 的 `basis_info`；
- 强平：规则里最长的那段基线（见 `rule_windows`），只取已经走完的分钟；
- 期权：当时有效期内最近一次期权计算记下的痛点与持仓，对照约 24 小时前的那一次。

**绝不读未来**：快照类只取 `ts_ms ≤ t`，K 线与强平桶只取 `t` 之前已经走完的。哪一类当时没有就不写进
`kinds`，依赖它的规则自动跳过。启动重建与停机补算不用这里的任何东西，仍是空的。
"""

from __future__ import annotations

from array import array
from bisect import bisect_left, bisect_right
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Final, cast

from common.logging import get_logger
from contract import DerivativesBlock, ExpiryRow, OptionsBlock
from market.calc.basis import basis_info
from market.calc.funding import funding_rows
from market.calc.oi import oi_rows
from market.calc.spot import spot_rows
from market.calc.types import BasisInputs
from market.domain import ClosePoint, MarketKind, PriceSnap, Venue
from market.domain_p2 import ExpiryStat, LiqBucket
from market.ports import Store
from market.rules import MarketRules
from market.runtime.p2.frames import DAY_MS, MINUTE_MS, SPOT
from market.runtime.p2.rule_windows import (
    LIQ_RULE,
    expiry_reference,
    liq_start_ms,
    liq_window,
)
from market.runtime.p2.sliding import SlidingWindow
from market.runtime.p2.snapshot import Extras
from market.runtime.tuning import HOUR_MS
from market.sentinel.types import DataKind, EngineCfg

__all__ = ["ExtrasParams", "HistoryExtras"]

_log = get_logger(__name__)
_MARK: Final[MarketKind] = "mark"
_VENUES: Final[tuple[Venue, ...]] = ("binance", "bybit", "okx")
_SETTLE_HOUR: Final = 8  # Deribit 交割日 08:00 UTC
_SHARE_DP: Final = 4
_HOURS_DP: Final = 2
_NOTE: Final = "历史回放只有各交割日的痛点与持仓量，期权链的其余指标没有历史"


@dataclass(frozen=True, slots=True)
class ExtrasParams:
    """三类输入的口径，与线上同源。

    Attributes:
        rules: P1 的规则（基差的统计天数、抽样步长、告警档，以及规则版本）。
        price_fresh_ms: 价格快照的有效期；超过它算当时没有基差。
        options_fresh_ms: 期权计算结果的有效期；超过它算当时没有期权数据。
    """

    rules: MarketRules
    price_fresh_ms: int
    options_fresh_ms: int


@dataclass(frozen=True, slots=True)
class _Closes:
    """一条抽样收盘价序列与它的开盘时刻索引。"""

    points: tuple[ClosePoint, ...]
    opens: array[int]

    @classmethod
    def of(cls, points: tuple[ClosePoint, ...]) -> _Closes:
        return cls(points, array("q", (point.ts_ms for point in points)))

    def closed(self, start_ms: int, t_ms: int) -> tuple[ClosePoint, ...]:
        """`start_ms` 起、`t_ms` 时已经走完的那些分钟。"""
        return self.points[
            bisect_left(self.opens, start_ms) : bisect_right(self.opens, t_ms - MINUTE_MS)
        ]


def _settles_at(expiry: str) -> int:
    moment = datetime.fromisoformat(expiry).replace(hour=_SETTLE_HOUR, tzinfo=UTC)
    return int(moment.timestamp() * 1000)


def _expiry_row(stat: ExpiryStat, total_oi: float, t_ms: int) -> ExpiryRow:
    left_h = (_settles_at(stat.expiry) - t_ms) / HOUR_MS
    return ExpiryRow(
        expiry=stat.expiry,
        rem_h=round(max(0.0, left_h), _HOURS_DP),
        oi_btc=stat.oi_base,
        oi_share=round(stat.oi_base / total_oi, _SHARE_DP) if total_oi > 0 else 0.0,
        max_pain=stat.max_pain,
        call_wall=None,
        put_wall=None,
        expected_move_up=None,
        expected_move_dn=None,
        atm_iv=None,
    )


def _options_block(
    symbol: str, stats: Sequence[ExpiryStat], t_ms: int, rule_version: str
) -> OptionsBlock:
    """只有痛点与持仓量的期权块；没有历史的指标一律留空，不拿别的数顶替。"""
    total_oi = sum(stat.oi_base for stat in stats)
    return OptionsBlock(
        underlying=symbol,
        dvol=None,
        skew_25d_7d=None,
        pc_ratio_oi=None,
        gex_total_m=None,
        gamma_flip=None,
        dealer_assumption=_NOTE,
        rule_version=rule_version,
        expiries=tuple(_expiry_row(stat, total_oi, t_ms) for stat in stats),
        gex_profile=(),
        levels=(),
    )


@dataclass(slots=True)
class HistoryExtras:
    """按时刻给出 `Extras`；时刻要由早到晚地问（强平窗口只往前滑，倒着问会退回整段读）。

    Attributes:
        end_ms: 收盘价序列预先读到这里为止；更晚的时刻不会来问。
    """

    store: Store
    symbol: str
    cfg: EngineCfg
    params: ExtrasParams
    end_ms: int
    _primary: Venue = field(init=False)
    _perp: _Closes = field(init=False)
    _spot: _Closes = field(init=False)
    _liq: SlidingWindow[LiqBucket] = field(init=False)

    def __post_init__(self) -> None:
        basis = self.params.rules.basis
        self._primary = cast("Venue", basis.primary_venue)
        step_ms = basis.series_step_min * MINUTE_MS
        self._perp, self._spot = (
            _Closes.of(
                self.store.closes_sampled(
                    self._primary, market, self.symbol, 0, self.end_ms, step_ms
                )
            )
            for market in (_MARK, SPOT)
        )
        self._liq = liq_window(self.store, self.symbol, settled=True)
        _log.info("history_extras_loaded", end_ms=self.end_ms, mark_points=len(self._perp.points),
                  spot_points=len(self._spot.points))  # fmt: skip

    def _price(self, venue: Venue, t_ms: int) -> PriceSnap | None:
        start_ms = t_ms - self.params.price_fresh_ms
        snaps = self.store.price_snaps(venue, self.symbol, start_ms, t_ms + 1)
        return snaps[-1] if snaps else None

    def _derivatives(self, t_ms: int) -> DerivativesBlock | None:
        """只有基差的衍生品块（其余各行为空）；主场所当时没有基差时为 None。"""
        primary = self._price(self._primary, t_ms)
        if primary is None or primary.mark_price is None or primary.spot_price is None:
            return None
        rules = self.params.rules
        found = {venue: self._price(venue, t_ms) for venue in _VENUES}
        start_ms = t_ms - rules.basis.stats_days * DAY_MS
        inputs = BasisInputs(
            prices={venue: snap for venue, snap in found.items() if snap is not None},
            perp_closes=self._perp.closed(start_ms, t_ms),
            spot_closes=self._spot.closed(start_ms, t_ms),
        )
        return DerivativesBlock(
            funding=funding_rows((), t_ms, rules.funding),
            oi=oi_rows((), t_ms, rules.oi, tolerance_ms=0),
            spot=spot_rows((), t_ms, None, rules.spot),
            basis=basis_info(inputs, t_ms, rules.basis),
            rule_version=rules.rule_version,
        )

    def _buckets(self, t_ms: int) -> tuple[LiqBucket, ...]:
        """规则要看的那段强平桶；当前窗口里一个桶都没有（那会儿没在采）时为空。"""
        start_ms = liq_start_ms(self.cfg, t_ms)
        if start_ms is None:
            return ()
        end_ms = t_ms // MINUTE_MS * MINUTE_MS
        window_ms = round(self.cfg.rules[LIQ_RULE].params.get("window_min", 0.0) * MINUTE_MS)
        rows = self._liq.read(start_ms, end_ms)
        return rows if rows and rows[-1].open_ms >= end_ms - window_ms else ()

    def _options(self, t_ms: int) -> OptionsBlock | None:
        start_ms = t_ms - self.params.options_fresh_ms
        rows = self.store.expiry_stats(self.symbol, start_ms, t_ms + 1)
        if not rows:
            return None
        latest = tuple(row for row in rows if row.ts_ms == rows[-1].ts_ms)
        return _options_block(self.symbol, latest, t_ms, self.params.rules.rule_version)

    def at(self, t_ms: int) -> Extras:
        """`t_ms` 那一刻的三类输入。

        Raises:
            StorageError: 读库失败（回放不许悄悄少一样）。
        """
        derivatives, liq = self._derivatives(t_ms), self._buckets(t_ms)
        options = self._options(t_ms)
        present: tuple[tuple[DataKind, bool], ...] = (
            ("basis", derivatives is not None),
            ("liq", bool(liq)),
            ("options", options is not None),
        )
        return Extras(
            derivatives=derivatives,
            options=options,
            liq=liq,
            expiry_stats_prev=()
            if options is None
            else expiry_reference(self.store, self.symbol, self.cfg, t_ms),
            kinds=frozenset(kind for kind, has in present if has),
        )
