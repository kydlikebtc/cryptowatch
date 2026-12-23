"""`range.wave.boosters` 里的 `E_btc_qqq`（规格 9.5）：由因子函数现算，不另写一套算法。

和因子面板用同一个函数、同一份参数、同一个截止时刻（整点，过了 `MARKET_P4_PANEL_SETTLE_S` 才换
到新的一格），所以箱体卡片上的数与因子面板对得上。值的单位是百分点（7 日对数收益之差 × 100）。
"""

from __future__ import annotations

from typing import Final

from common.logging import get_logger
from contract import Booster, RangeBlock
from market.config import Settings
from market.p4.macro.setup import QQQ_SOURCE, MacroSetup
from market.p4.panel_job import hour_grid, load_factors
from quant.asof import AsOf
from quant.factors.registry import lookup
from quant.factors.spec import FactorSpec, RawResult
from quant.series import DAY_MS, HOUR_MS, SeriesReader

__all__ = ["BOOSTER_ID", "QqqBooster", "build_booster"]

_log = get_logger(__name__)
_MS_PER_S: Final = 1000
BOOSTER_ID: Final = "E_btc_qqq"


class QqqBooster:
    """只在计算线程里用。算出过值的那一格不再重算；没算出来的下一轮再试。"""

    def __init__(self, spec: FactorSpec, setup: MacroSetup, *, settle_ms: int) -> None:
        self._spec = spec
        self._setup = setup
        self._settle_ms = settle_ms
        self._texts = setup.wiring.booster
        self._days = f"{spec.params.integer('window_h') * HOUR_MS / DAY_MS:g}"
        self._done: tuple[int, Booster] | None = None

    def patch(self, block: RangeBlock, now_ms: int, reader: SeriesReader) -> RangeBlock:
        """换掉占位的那一项，其余原样。算法出意外时标不可用，不留着「没有数据源」的旧说法。"""
        try:
            fresh = self.compute(now_ms, reader)
        except Exception as exc:
            _log.exception("btc_qqq_failed", now_ms=now_ms, error=type(exc).__name__)
            fresh = self._missing(self._setup.wiring.internal_reason)
        boosters = tuple(fresh if b.id == BOOSTER_ID else b for b in block.wave.boosters)
        wave = block.wave.model_copy(update={"boosters": boosters})
        return block.model_copy(update={"wave": wave})

    def compute(self, now_ms: int, reader: SeriesReader) -> Booster:
        """当前这一格的读数。"""
        if not self._setup.enabled(QQQ_SOURCE):
            return self._missing(self._setup.wiring.disabled_reason)
        t_ms = hour_grid(now_ms - self._settle_ms)
        if self._done is not None and self._done[0] == t_ms:
            return self._done[1]
        result = self._raw(reader, t_ms)
        if result.raw is None:
            _log.info("btc_qqq_unavailable", t_ms=t_ms, reason=result.reason)
            return self._missing(self._texts.why(result.reason).replace("{days}", self._days))
        booster = Booster(
            id=BOOSTER_ID, label=self._spec.label, value=result.raw, available=True,
            reading=self._reading(result.raw),
        )  # fmt: skip
        self._done = (t_ms, booster)
        _log.info("btc_qqq_computed", t_ms=t_ms, value=result.raw)
        return booster

    def _raw(self, reader: SeriesReader, t_ms: int) -> RawResult:
        fn = lookup(self._spec.fn) if self._spec.enabled else None
        if fn is None:
            return RawResult.missing("disabled")
        return fn(AsOf(reader, t_ms, strict=True), t_ms, self._spec.params)

    def _reading(self, value: float) -> str:
        texts = self._texts
        if abs(value) < texts.level_band_pp:
            template = texts.level
        else:
            template = texts.ahead if value > 0 else texts.behind
        return template.replace("{value}", f"{abs(value):.1f}").replace("{days}", self._days)

    def _missing(self, reading: str) -> Booster:
        return Booster(
            id=BOOSTER_ID, label=self._spec.label, value=None, available=False, reading=reading
        )


def build_booster(setup: MacroSetup, settings: Settings) -> QqqBooster | None:
    """装配；因子规则读不到时返回 None：箱体卡片保留占位，宏观条目不受影响。"""
    try:
        spec = load_factors(settings.p4_rules_dir).by_id()[BOOSTER_ID]
        return QqqBooster(spec, setup, settle_ms=settings.p4_panel_settle_s * _MS_PER_S)
    except Exception as exc:
        _log.exception("btc_qqq_disabled", error=type(exc).__name__)
        return None
