"""哨兵事后表现的无条件基准：全部正式格的同窗口标签，每格每窗口只算一次（规格第 7 节）。

基准必须与事件**同期**，而两边的寿命不同：事件副本长期保留，1m 条只留 220 天。每次从 K 线重算的话，
时间一长基准会比事件少掉早期那一段，所以算好的标签按月分段存进 `p4_kv`，重启和清理都不影响。
键带规则版本：规则变了就换一套，不混用。
"""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Final

from common.logging import get_logger
from market.domain import MarketKind, Venue
from market.p4.storage import P4Store
from quant.labels import Label, forward_label
from quant.outcomes import OutcomeRules, due_ms
from quant.series import HOUR_MS, Bar, SeriesReader, official_grid

__all__ = ["KV_PREFIX", "MARKET", "VENUE", "BaselineLabels", "WindowBars", "window_bars"]

_log = get_logger(__name__)

VENUE: Final[Venue] = "binance"
MARKET: Final[MarketKind] = "perp"
"""收益口径的 K 线：币安永续，与哨兵事件的现价同一个来源。"""
KV_PREFIX: Final = "outcomes.baseline"
_MS_PER_S: Final = 1000
_PCT: Final = 100

WindowBars = Callable[[int, int], tuple[Bar, ...]]
"""（起点时刻, 窗口小时数）→ 收盘落在 (起点, 起点 + 窗口] 里、自身够完整的 15m 条。"""


def window_bars(reader: SeriesReader, rules: OutcomeRules) -> WindowBars:
    """按窗口取 15m 条。

    条由 1m 聚合，自身覆盖度低于 `min_coverage_pct` 的当作没有：只剩几分钟的一根不能算一整根，
    否则「覆盖率」数的是根数，停机时段会被悄悄算进去。
    """
    need = rules.min_coverage_pct / _PCT

    def read(t_ms: int, window_h: int) -> tuple[Bar, ...]:
        found = reader.bars(VENUE, MARKET, "15m", t_ms, t_ms + window_h * HOUR_MS)
        return tuple(bar for bar in found if bar.coverage >= need)

    return read


def _month(t_ms: int) -> str:
    return datetime.fromtimestamp(t_ms / _MS_PER_S, UTC).strftime("%Y-%m")


def _encode(labels: Mapping[int, Label]) -> str:
    return json.dumps([
        [x.t_ms, x.entry_px, x.ret_pct, x.mfe_pct, x.mae_pct, x.used, x.expected]
        for _, x in sorted(labels.items())
    ])  # fmt: skip


def _decode(raw: str, window_h: int) -> dict[int, Label]:
    """`_encode` 的逆。

    Raises:
        ValueError / TypeError: 内容认不出来。
    """
    rows = [
        Label(int(t), window_h, float(entry), float(ret), float(mfe), float(mae), int(used), int(n))
        for t, entry, ret, mfe, mae, used, n in json.loads(raw)
    ]
    return {row.t_ms: row for row in rows}


class BaselineLabels:
    """基准标签的缓存：内存一份、`p4_kv` 一份。只在计算线程里用，不加锁。"""

    def __init__(self, store: P4Store, rules: OutcomeRules, *, prefix: str = KV_PREFIX) -> None:
        """
        Args:
            prefix: `p4_kv` 键的前缀。内存里的那份不会去看别人写了什么，两个任务共用一套键会互相盖掉
                对方新算的月份，所以各用各的前缀。
        """
        self._store = store
        self._rules = rules
        self._prefix = prefix
        self._months: dict[tuple[int, str], dict[int, Label]] = {}
        self._written_off: set[tuple[int, int]] = set()

    def refresh(
        self, read: WindowBars, start_ms: int, now_ms: int, *, settled: bool
    ) -> Mapping[int, tuple[Label, ...]]:
        """补算新走完窗口的格，返回 `[start_ms, now_ms]` 内全部已有的标签。

        Args:
            read: 取 K 线的函数（见 `window_bars`），只能看到 `now_ms` 为止的数据。
            start_ms: 第一条事件的触发时刻；更早的格不参与（不同期）。
            settled: 历史回补是否已经做完。没做完时缺数据的格不作废，等下一轮再试。

        Returns:
            窗口小时数 → 标签，按时刻升序。每个窗口都有键，没有样本为空。
        """
        return {
            window_h: self._window(read, window_h, start_ms, now_ms, settled=settled)
            for window_h in self._rules.windows_h
        }

    def _window(
        self, read: WindowBars, window_h: int, start_ms: int, now_ms: int, *, settled: bool
    ) -> tuple[Label, ...]:
        span_ms = due_ms(0, window_h, self._rules)
        slots = official_grid(start_ms - 1, now_ms - span_ms)
        fresh: defaultdict[str, dict[int, Label]] = defaultdict(dict)
        missing = 0
        for t_ms in slots:
            if t_ms in self._month(window_h, _month(t_ms)) or (window_h, t_ms) in self._written_off:
                continue
            got = forward_label(
                read(t_ms, window_h), t_ms, window_h,
                min_coverage=self._rules.min_coverage_pct / _PCT,
            )  # fmt: skip
            if isinstance(got, Label):
                fresh[_month(t_ms)][t_ms] = got
                continue
            missing += 1
            if settled and now_ms > t_ms + span_ms + self._rules.give_up_h * HOUR_MS:
                self._written_off.add((window_h, t_ms))
        self._save(window_h, fresh, now_ms)
        if fresh or missing:
            _log.info("outcome_baseline_extended", window_h=window_h, missing=missing,
                      added=sum(len(found) for found in fresh.values()),
                      prefix=self._prefix)  # fmt: skip
        known = (self._month(window_h, _month(t_ms)).get(t_ms) for t_ms in slots)
        return tuple(label for label in known if label is not None)

    # ------------------------------------------------------------ 按月分段的存取
    def _key(self, window_h: int, month: str) -> str:
        return f"{self._prefix}:{self._rules.rule_version}:{window_h}h:{month}"

    def _month(self, window_h: int, month: str) -> dict[int, Label]:
        slot = (window_h, month)
        if slot not in self._months:
            self._months[slot] = self._load(window_h, month)
        return self._months[slot]

    def _load(self, window_h: int, month: str) -> dict[int, Label]:
        key = self._key(window_h, month)
        raw = self._store.kv_get(key)
        if raw is None:
            return {}
        try:
            return _decode(raw, window_h)
        except (ValueError, TypeError) as exc:
            _log.warning("outcome_baseline_unreadable", key=key, error=str(exc))
            return {}

    def _save(self, window_h: int, fresh: Mapping[str, Mapping[int, Label]], now_ms: int) -> None:
        for month, labels in fresh.items():
            merged = {**self._month(window_h, month), **labels}
            self._store.kv_set(self._key(window_h, month), _encode(merged), now_ms)
            self._months[window_h, month] = merged
