"""链上哨兵事后表现的无条件基准：定义与行情侧的 `sentinel_stats` 相同。

基准 = 第一条现行版本事件以来，全部正式格（UTC 0 / 4 / 8 / 12 / 16 / 20 点）的同窗口标签。它必须与
事件同期，而 1 分钟条只留有限的天数，所以每格只算一次、存进 `outcome_baseline_labels`；键带事后表现
规则的版本，规则变了就换一套。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping

from chain.ports import ChainStore
from chain.runtime.outcome_bars import OutcomeBars
from chain.runtime.tuning import HOUR_MS
from common.logging import get_logger
from quant.labels import Label, forward_label
from quant.outcomes import OutcomeRules, due_ms
from quant.series import official_grid

__all__ = ["BaselineLabels"]

_log = get_logger(__name__)
_PCT = 100


class BaselineLabels:
    """基准标签的补算与读取。只在计算线程里用，不加锁。"""

    def __init__(
        self, store: ChainStore, rules: OutcomeRules, *, halted: Callable[[], bool]
    ) -> None:
        self._store = store
        self._rules = rules
        self._halted = halted
        self._written_off: set[tuple[int, int]] = set()

    def known(self, start_ms: int) -> Mapping[int, tuple[Label, ...]]:
        """窗口小时数 → `start_ms` 起已有的标签，按时刻升序；每个窗口都有键，没有样本为空。"""
        version = self._rules.rule_version
        return {
            window_h: self._store.baseline_labels(version, window_h, start_ms)
            for window_h in self._rules.windows_h
        }

    def extend(
        self, bars: OutcomeBars, start_ms: int, until_ms: Mapping[int, int], now_ms: int,
        *, settled: bool,
    ) -> None:  # fmt: skip
        """补算新走完窗口的格并存库。

        Args:
            start_ms: 第一条现行版本事件的触发时刻；更早的格不同期，不参与。
            until_ms: 窗口小时数 → 能算到哪一格为止（含）。
            settled: 行情已经稳定。没稳定时缺数据的格不作废，下一轮再试。

        Raises:
            MarketDbError: 行情库读到一半失败；已经存好的窗口不受影响。
        """
        for window_h in self._rules.windows_h:
            self._extend_window(bars, window_h, start_ms, until_ms[window_h], now_ms,
                                settled=settled)  # fmt: skip

    def _extend_window(
        self, bars: OutcomeBars, window_h: int, start_ms: int, until_ms: int, now_ms: int,
        *, settled: bool,
    ) -> None:  # fmt: skip
        version = self._rules.rule_version
        have = {label.t_ms for label in self._store.baseline_labels(version, window_h, start_ms)}
        added: list[Label] = []
        missing = 0
        for t_ms in official_grid(start_ms - 1, until_ms):
            if self._halted():
                break
            if t_ms in have or (window_h, t_ms) in self._written_off:
                continue
            got = forward_label(
                bars.window(t_ms, window_h), t_ms, window_h,
                min_coverage=self._rules.min_coverage_pct / _PCT,
            )  # fmt: skip
            if isinstance(got, Label):
                added.append(got)
                continue
            missing += 1
            overdue_ms = now_ms - due_ms(t_ms, window_h, self._rules)
            if settled and overdue_ms > self._rules.give_up_h * HOUR_MS:
                self._written_off.add((window_h, t_ms))
        self._store.insert_baseline_labels(version, added)
        if added or missing:
            _log.info("outcome_baseline_extended", window_h=window_h, added=len(added),
                      missing=missing, settled=settled)  # fmt: skip
