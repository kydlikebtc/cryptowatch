"""回放样本自己的无条件基准（P6 规格 1.10 / 3.2）：回放与它发生的那段历史比，不与线上那段比。

「回放」一栏有两部分，各有各的时段：

- 长回放导入的事件：几年的历史，行情库里没有那么久的 K 线。导入时手边正好有同一份导出的 15m 条，就把
  那一段全部正式格的收益当场算完，只存汇总（`ReplayBaseline`），写进 `p4_kv`；
- 重启重建出来的事件：就在最近，用线上那套逐格标签（`BaselineLabels`），只取首末两条事件之间的格。

两段不重叠，合成一个基准就是把格数、涨的格数、收益之和分别相加。

**样本与基准不会错配**：基准的键带着那批样本的指纹，先写基准、再整份替换样本。替换失败时库里还是旧样本，
按旧指纹找到的还是旧基准；样本以别的途径变过，就找不到基准，页面不给「比同期」，而不是配上别人的。
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Final

from common.logging import get_logger
from market.p4.storage import P4Store
from quant.labels import Label, forward_label
from quant.outcomes import BaselineStat, Outcome, OutcomeEvent, OutcomeRules, Period
from quant.series import DAY_MS, HOUR_MS, Bar, official_grid

__all__ = [
    "KV_PREFIX",
    "ReplayBaseline",
    "WindowSums",
    "baseline_key",
    "load_replay_baseline",
    "measure",
    "replay_stats",
    "save_replay_baseline",
]

_log = get_logger(__name__)
_PCT: Final = 100
_DIGEST_CHARS: Final = 16
KV_PREFIX: Final = "outcomes.replay_baseline"
"""`p4_kv` 键的前缀，后面接样本指纹。每次导入留下一条几百字节的记录，旧的不清理。"""


@dataclass(frozen=True, slots=True)
class WindowSums:
    """一批正式格在一个窗口上的汇总；相加即合并。

    Attributes:
        n / up: 格数、其中收益大于 0 的。
        ret / abs_ret: 收益之和、收益绝对值之和，%。
    """

    n: int = 0
    up: int = 0
    ret: float = 0.0
    abs_ret: float = 0.0

    @classmethod
    def of(cls, returns: Sequence[float]) -> WindowSums:
        """一批收益的汇总。"""
        return cls(len(returns), sum(r > 0 for r in returns), sum(returns), sum(map(abs, returns)))

    def __add__(self, other: WindowSums) -> WindowSums:
        return WindowSums(self.n + other.n, self.up + other.up, self.ret + other.ret,
                          self.abs_ret + other.abs_ret)  # fmt: skip

    def stat(self, period: Period, window_h: int) -> BaselineStat:
        """换成块里的一格；一个样本都没有时数字为 None，不是 0。"""
        if self.n == 0:
            return BaselineStat(period, window_h, 0, None, None, None)
        return BaselineStat(period, window_h, self.n, _PCT * self.up / self.n, self.ret / self.n,
                            self.abs_ret / self.n)  # fmt: skip


@dataclass(frozen=True, slots=True)
class ReplayBaseline:
    """长回放那段历史的基准。

    Attributes:
        rule_version: 算它时的收益规则版本；与现行的不同就不用。
        data_hash: 所用导出的指纹，与样本同一份。
        from_ms / to_ms: 时段：首条事件 → 导出终点与开发区终点中较早的一个。
        windows: 窗口小时数 → 汇总。
    """

    rule_version: str
    data_hash: str
    from_ms: int
    to_ms: int
    windows: Mapping[int, WindowSums]

    def dumps(self) -> str:
        """存进 `p4_kv` 的文本。"""
        cells = {h: [s.n, s.up, s.ret, s.abs_ret] for h, s in self.windows.items()}
        return json.dumps({
            "rule_version": self.rule_version, "data_hash": self.data_hash,
            "from_ms": self.from_ms, "to_ms": self.to_ms, "windows": cells,
        })  # fmt: skip

    @classmethod
    def loads(cls, raw: str) -> ReplayBaseline:
        """`dumps` 的逆。

        Raises:
            ValueError / TypeError / KeyError / AttributeError: 内容认不出来。
        """
        data = json.loads(raw)
        windows = {
            int(h): WindowSums(int(n), int(up), float(ret), float(abs_ret))
            for h, (n, up, ret, abs_ret) in data["windows"].items()
        }
        return cls(str(data["rule_version"]), str(data["data_hash"]), int(data["from_ms"]),
                   int(data["to_ms"]), windows)  # fmt: skip


def measure(
    bars: Sequence[Bar], span: tuple[int, int], rules: OutcomeRules, data_hash: str
) -> ReplayBaseline:
    """`span` 内每个走得完窗口的正式格都算一遍收益，与事件用的是同一批 K 线、同一个函数。

    Args:
        bars: 15m 条，升序。
        span: 时段两端；窗口越过右端的格不算，与事件的收法一致。
    """
    need = rules.min_coverage_pct / _PCT
    start_ms, end_ms = span
    windows: dict[int, WindowSums] = {}
    for window_h in rules.windows_h:
        grid = official_grid(start_ms - 1, end_ms - window_h * HOUR_MS)
        labels = (forward_label(bars, t_ms, window_h, min_coverage=need) for t_ms in grid)
        returns = [label.ret_pct for label in labels if isinstance(label, Label)]
        windows[window_h] = WindowSums.of(returns)
        _log.info("replay_baseline_measured", window_h=window_h, slots=len(grid),
                  labelled=len(returns))  # fmt: skip
    return ReplayBaseline(rules.rule_version, data_hash, start_ms, end_ms, windows)


def baseline_key(outcomes: Iterable[Outcome]) -> str:
    """一批样本对应的键：事件、窗口、收益有一处不同就是另一个键，与先后次序无关。"""
    lines = sorted(f"{item.event_id}:{item.window_h}:{item.ret_pct!r}" for item in outcomes)
    digest = hashlib.sha256("\n".join(lines).encode()).hexdigest()
    return f"{KV_PREFIX}:{digest[:_DIGEST_CHARS]}"


def save_replay_baseline(
    store: P4Store, outcomes: Iterable[Outcome], baseline: ReplayBaseline, now_ms: int
) -> None:
    """存下这批样本的基准；必须先于样本入库（见模块说明）。

    Raises:
        StorageError: 写库失败；这时样本还没有动。
    """
    store.kv_set(baseline_key(outcomes), baseline.dumps(), now_ms)


def load_replay_baseline(
    store: P4Store, outcomes: Iterable[Outcome], rules: OutcomeRules
) -> ReplayBaseline | None:
    """库里这批样本的基准；没有、认不出来、或是旧收益规则算的都返回 None（不给「比同期」）。

    Args:
        outcomes: `p4_replay_outcomes` 里的全部结果，不能先按版本筛过。
    """
    key = baseline_key(outcomes)
    raw = store.kv_get(key)
    if raw is None:
        return None
    try:
        found = ReplayBaseline.loads(raw)
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        _log.warning("replay_baseline_unreadable", key=key, error=str(exc))
        return None
    if found.rule_version != rules.rule_version:
        _log.warning("replay_baseline_outdated", stored=found.rule_version,
                     current=rules.rule_version)  # fmt: skip
        return None
    return found


def _between(events: Sequence[OutcomeEvent], after_ms: int) -> tuple[int, int] | None:
    """晚于 `after_ms` 的事件的首末时刻；一条都没有返回 None。"""
    times = [event.ts_ms for event in events if event.ts_ms > after_ms]
    return (min(times), max(times)) if times else None


def _sums(
    labels: Sequence[Label], span: tuple[int, int], skip: ReplayBaseline | None
) -> WindowSums:
    """首末两条事件之间的格；长回放已经算过的那一段不重复算。"""
    return WindowSums.of([
        label.ret_pct for label in labels
        if span[0] <= label.t_ms <= span[1]
        and (skip is None or not skip.from_ms <= label.t_ms <= skip.to_ms)
    ])  # fmt: skip


def replay_stats(
    rebuilt: Sequence[OutcomeEvent],
    labels: Mapping[int, Sequence[Label]],
    long: ReplayBaseline | None,
    now_ms: int,
    rules: OutcomeRules,
) -> tuple[BaselineStat, ...]:
    """回放一栏两个周期的基准；某个周期没有回放样本就不给那几格。

    Args:
        rebuilt: 重建出来的、真正参与统计的事件（被长回放盖住的不在里面）。
        labels: 窗口小时数 → 覆盖这些事件的逐格标签。
        long: 长回放那段的基准；没有导入过、或样本已经过期为 None。
    """
    recent_ms = now_ms - rules.recent_days * DAY_MS
    recent, whole = _between(rebuilt, recent_ms), _between(rebuilt, -1)

    def own(span: tuple[int, int] | None, window_h: int) -> WindowSums:
        return WindowSums() if span is None else _sums(labels.get(window_h, ()), span, long)

    out: list[BaselineStat] = []
    # 长回放伸进近 30 日时，汇总里分不出近期的那部分：宁可不给，也不拿几年的平均冒充
    if recent is not None and (long is None or long.to_ms <= recent_ms):
        out += [own(recent, h).stat("30d", h) for h in rules.windows_h]
    if whole is not None or long is not None:
        old = {} if long is None else long.windows
        out += [(own(whole, h) + old.get(h, WindowSums())).stat("all", h) for h in rules.windows_h]
    return tuple(out)
