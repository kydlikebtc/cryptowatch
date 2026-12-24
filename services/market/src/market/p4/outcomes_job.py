"""哨兵事后表现任务（规格第 7 节 / 9.2）：登记事件、到期回填、出 `sentinel_stats` 块。

每轮把新事件抄进自己的副本表（P2 的事件表只留 30 天）；每 900 秒做一次其余的事：补登记漏掉的事件、
回填到期的窗口、更新基准、按规则聚合、出块。所有写入都幂等，游标只在内存里：重启后第一轮就重算一遍。

**来源**：P2 的状态重建会按历史时刻产生事件，并带上「重建 / 补算期产生」的标记。它们不是线上真实
触发的，是用现行规则重放出来的历史样本，所以照样登记、照样回填，但统计时归到 `replay` 一栏，不冒充
`live`。标记随 P2 的事件表一起被清理，因此把这些事件的 id 另记在 `p4_kv` 里。
已经过去半小时以上、因而没有推送的事件也带这个标记，同样归到 `replay`。
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Collection, Sequence
from dataclasses import asdict, replace
from typing import Any, Final, Protocol, runtime_checkable

from common.logging import get_logger
from contract import (
    BLOCK_SPECS,
    MAX_STATS_ROWS,
    SAMPLE_MIN_N,
    SAMPLE_OK_N,
    SentinelEvent,
    SentinelStatsBlock,
)
from market.config import Settings
from market.p4.api import NOTHING, CycleCtx, JobResult, P4Deps
from market.p4.outcomes_baseline import MARKET, VENUE, BaselineLabels, WindowBars, window_bars
from market.p4.outcomes_replay import load_replay_baseline, replay_stats
from market.p4.storage import Giveup, P4Store
from market.ports import Store
from market.rules.macro_sentinels import load_macro_sentinel_rules
from market.rules.p2 import load_sentinel_rules
from quant.asof import AsOf
from quant.outcomes import (
    DEFAULT_OUTCOMES_FILE,
    BaselineStat,
    Outcome,
    OutcomeEvent,
    OutcomeRules,
    StatsRow,
    aggregate,
    baseline_stats,
    due_ms,
    fill,
    load_outcome_rules,
)
from quant.rules import ensure
from quant.series import TF_MS

__all__ = ["REBUILT_KEY", "OutcomesJob", "RebuiltMarks", "build_job"]

_log = get_logger(__name__)

_BLOCK: Final = "sentinel_stats"
_CADENCE_S: Final = BLOCK_SPECS[_BLOCK].default_cadence_s
_MS_PER_S: Final = 1000
_MINUTE_MS: Final = 60 * _MS_PER_S
_HOLD_MS: Final = 120 * _MINUTE_MS
"""休眠醒来、或行情断过之后，要连续正常多久才下「放弃」的结论。

一天以内的缺口下一轮就补上，更早的靠每小时一次的回补，所以给两小时。两轮之间隔得比它还久才算休眠过
（与链上服务同一口径）：短睡留下的缺口醒来一次就补齐，算进来的话，常开常合的电脑永远等不满两小时。
"""
REBUILT_KEY: Final = "outcomes.rebuilt_ids"
"""`p4_kv` 的键：由 P2 重建 / 补算产生、不算线上触发的事件 id，JSON 数组。"""
_DIGITS: Final = 4
"""块里百分数保留的小数位：比页面显示的多两位，又不至于把浮点尾巴发出去。"""


@runtime_checkable
class RebuiltMarks(Protocol):
    """能说出哪些事件是「重建 / 补算期产生」的存储（`MarketRepo` 具备；不在 `Store` 协议里）。"""

    def backfilled_event_ids(self, event_ids: Sequence[str]) -> frozenset[str]: ...


def _copy(event: SentinelEvent) -> OutcomeEvent:
    return OutcomeEvent(
        event_id=event.id, rule_id=event.rule_id, rule_version=event.rule_version, cat=event.cat,
        dir=event.dir, severity=event.severity, ts_ms=event.ts_ms, price=event.price,
        source="live",
    )  # fmt: skip


def _rounded(fields: dict[str, Any]) -> dict[str, Any]:
    """浮点数保留 `_DIGITS` 位小数；整数、字符串、None 原样。"""
    return {k: round(v, _DIGITS) if isinstance(v, float) else v for k, v in fields.items()}


class OutcomesJob:
    """见模块说明。只在计算线程里用，不加锁。"""

    name = "outcomes"

    def __init__(
        self, store: P4Store, rules: OutcomeRules, sentinel_versions: Collection[str], *,
        slack_ms: int,
    ) -> None:  # fmt: skip
        """
        Args:
            sentinel_versions: 现行的哨兵规则版本（每份规则文件一个）；块里只下发它们的统计。
            slack_ms: 到期判断的余量（半个主周期），避免调度抖动让一次出块整整晚一轮。
        """
        self._store = store
        self._rules = rules
        self._versions = frozenset(sentinel_versions)
        self._every_ms = _CADENCE_S * _MS_PER_S - slack_ms
        self._baseline = BaselineLabels(store, rules)
        self._next_ms = 0
        self._was_ready = False
        self._ran_ms: int | None = None
        self._hold_until_ms = 0
        self._rebuilt: frozenset[str] | None = None

    def due(self, now_ms: int) -> bool:
        """恒为真：每轮都要登记新事件；出块的周期在 `run` 里判断。"""
        return True

    def run(self, ctx: CycleCtx, deps: P4Deps) -> JobResult:
        """登记本轮新事件；到周期时回填并出块。

        P2 这一步的输出不在（`ctx.step` 为 None）说明启动时的历史回补或状态重建还没完：照常出块，但
        缺的数据可能马上就补上，这时不下「放弃」的结论；等它就绪立刻再算一轮，不等下个周期。
        整台机器休眠过、或行情正断着也一样：进程没有重启，P2 照样就绪，缺口却还没补。
        """
        self._register(ctx.new_events)
        self._watch_feed(ctx.now_ms, deps.market)
        ready = ctx.step is not None
        if ctx.now_ms < self._next_ms and (self._was_ready or not ready):
            return NOTHING
        settled = ready and ctx.now_ms >= self._hold_until_ms
        block = self._round(ctx.now_ms, deps, settled=settled)
        self._next_ms, self._was_ready = ctx.now_ms + self._every_ms, ready
        return JobResult(extra={_BLOCK: block}, cadences={_BLOCK: _CADENCE_S})

    def _watch_feed(self, now_ms: int, market: Store) -> None:
        """行情没有连着正常：中间睡过，或最新一根 1m 条已经落后，就把观察期往后推。

        合着盖子的电脑每次只醒几秒、又常常没有网，只看隔了多久不够：开盖那一轮行情还是断的。
        """
        gap_ms = 0 if self._ran_ms is None else now_ms - self._ran_ms
        bounds = market.bar_1m_bounds(VENUE, MARKET, self._store.symbol)
        self._ran_ms = now_ms  # 查成了才算看过：读库失败的这一轮不能把刚才那一觉盖过去
        lag_ms = None if bounds is None else now_ms - bounds[1] - _MINUTE_MS
        behind = lag_ms is None or lag_ms > self._rules.settle_delay_min * _MINUTE_MS
        if gap_ms <= _HOLD_MS and not behind:
            return
        if now_ms >= self._hold_until_ms:  # 已经在观察期里就不再说一遍
            _log.info("outcomes_paused", now_ms=now_ms, gap_ms=gap_ms, bars_lag_ms=lag_ms,
                      hold_ms=_HOLD_MS)  # fmt: skip
        self._hold_until_ms = now_ms + _HOLD_MS

    # ------------------------------------------------------------ 登记
    def _register(self, events: Sequence[SentinelEvent]) -> int:
        wanted = [_copy(event) for event in events if event.cat not in self._rules.exclude_cats]
        added = self._store.register_events(wanted) if wanted else 0
        if added:
            _log.info("outcome_events_registered", offered=len(events), added=added)
        return added

    def _sweep(self, market: Store, now_ms: int) -> frozenset[str]:
        """把 P2 事件表里还在的事件全部补登记一遍，返回全部「重建出来的」事件 id。

        补的是：本任务上线之前的、P4 某轮失败漏掉的、P2 重建直接写库而不经过主循环的。
        """
        events = market.sentinel_events(0, now_ms + 1)
        self._register(events)
        known = self._rebuilt_ids()
        if not isinstance(market, RebuiltMarks):
            _log.warning("outcome_rebuilt_marks_unsupported", store=type(market).__name__)
            return known
        merged = known | market.backfilled_event_ids([event.id for event in events])
        if merged != known:
            self._store.kv_set(REBUILT_KEY, json.dumps(sorted(merged)), now_ms)
            _log.info("outcome_rebuilt_events_noted", added=len(merged - known), total=len(merged))
        self._rebuilt = merged
        return merged

    def _rebuilt_ids(self) -> frozenset[str]:
        if self._rebuilt is None:
            raw = self._store.kv_get(REBUILT_KEY)
            self._rebuilt = frozenset() if raw is None else frozenset(json.loads(raw))
        return self._rebuilt

    # ------------------------------------------------------------ 回填
    def _first_open(self, market: Store, event: OutcomeEvent) -> float | None:
        """事件没带价格时的触发价：触发后第一根 1m 条的开盘价。

        只在一根 15m 条的长度内找（与收益标签的分辨率相同）；断流更久才恢复的价格已经不是触发价。
        """
        if event.price is not None:
            return None
        end_ms = event.ts_ms + TF_MS["15m"]
        found = market.bars_1m(VENUE, MARKET, self._store.symbol, event.ts_ms, end_ms)
        return found[0].open if found else None

    def _fill_window(
        self, window_h: int, now_ms: int, read: WindowBars, market: Store, *, settled: bool
    ) -> Counter[str]:
        """回填一个窗口里全部到期的事件，返回各种结果的个数。"""
        outcomes: list[Outcome] = []
        giveups: list[Giveup] = []
        tally: Counter[str] = Counter()
        until_ms = now_ms - due_ms(0, window_h, self._rules)
        for event in self._store.pending_events(window_h, until_ms):
            got = fill(event, window_h, read(event.ts_ms, window_h), now_ms, self._rules,
                       first_open_after=self._first_open(market, event))  # fmt: skip
            if got.outcome is not None:
                outcomes.append(got.outcome)
            elif got.status == "give_up" and settled:
                giveups.append(Giveup(event.event_id, window_h, str(got.reason), now_ms))
                _log.warning("outcome_give_up", event_id=event.event_id, rule_id=event.rule_id,
                             window_h=window_h, ts_ms=event.ts_ms, reason=got.reason)  # fmt: skip
            status = "retry" if got.status == "give_up" and not settled else got.status
            tally[status if got.reason is None else f"{status}:{got.reason}"] += 1
        self._store.insert_outcomes(outcomes)
        self._store.insert_giveups(giveups)
        return tally

    # ------------------------------------------------------------ 聚合
    def _replay_rows(
        self, rebuilt: Sequence[OutcomeEvent], outcomes: Sequence[Outcome], now_ms: int,
        read: WindowBars, *, settled: bool,
    ) -> tuple[tuple[StatsRow, ...], tuple[BaselineStat, ...]]:  # fmt: skip
        """回放一栏 = 长回放导入的样本 + 重建出来的事件，连同它们自己那段历史的基准。

        长回放盖住的那段时间以它为准：同一段历史重放两遍不是两份样本。基准只取回放样本自己的时段
        （见 `outcomes_replay`），不拿线上那段时间的凑数；早先导入的长回放没有带基准，`edge_pct`
        为 None，重新导入一次就有。旧规则版本的长回放整份不看：它的事件可能与重建出来的同 id
        （id 不含版本），结果混进来就成了同一条事件的两份。
        """
        stored, stored_outcomes = self._store.replay_outcomes()
        long_events = [event for event in stored if event.rule_version in self._versions]
        long_ids = {event.event_id for event in long_events}
        if len(long_events) < len(stored):
            _log.warning("outcomes_long_replay_outdated", versions=sorted(self._versions),
                         skipped=len(stored) - len(long_events), kept=len(long_events))  # fmt: skip
        times = [event.ts_ms for event in long_events]
        kept = [
            replace(event, source="replay") for event in rebuilt
            if not times or not min(times) <= event.ts_ms <= max(times)
        ]  # fmt: skip
        ids = {event.event_id for event in kept}
        found = [
            *(o for o in stored_outcomes if o.event_id in long_ids),
            *(o for o in outcomes if o.event_id in ids),
        ]
        labels = (
            self._baseline.refresh(read, min(e.ts_ms for e in kept), now_ms, settled=settled)
            if kept else {}
        )  # fmt: skip
        long = (
            load_replay_baseline(self._store, stored_outcomes, self._rules) if long_events else None
        )
        if long_events and long is None:
            _log.info("outcomes_long_replay_without_baseline", events=len(long_events))
            baseline: tuple[BaselineStat, ...] = ()
        else:
            baseline = replay_stats(kept, labels, long, now_ms, self._rules)
        rows = aggregate((*long_events, *kept), found, baseline, now_ms, self._rules)
        return rows, baseline

    def _round(self, now_ms: int, deps: P4Deps, *, settled: bool) -> SentinelStatsBlock:
        rebuilt = self._sweep(deps.market, now_ms)
        read = window_bars(AsOf(deps.reader, now_ms, strict=True), self._rules)
        tallies = {
            f"{h}h": dict(self._fill_window(h, now_ms, read, deps.market, settled=settled))
            for h in self._rules.windows_h
        }
        events = [e for e in self._store.outcome_events(0, now_ms + 1)
                  if e.rule_version in self._versions]  # fmt: skip
        live = [event for event in events if event.event_id not in rebuilt]
        labels = (
            self._baseline.refresh(read, live[0].ts_ms, now_ms, settled=settled) if live else {}
        )
        baseline = baseline_stats(labels, now_ms, self._rules)
        outcomes = self._store.outcomes()
        live_rows = aggregate(live, outcomes, baseline, now_ms, self._rules)
        others = [event for event in events if event.event_id in rebuilt]
        replay_rows, replay_baseline = self._replay_rows(
            others, outcomes, now_ms, read, settled=settled
        )
        _log.info(
            "outcomes_round_done", now_ms=now_ms, settled=settled, filled=tallies, live=len(live),
            rebuilt=len(others), live_rows=len(live_rows), replay_rows=len(replay_rows),
            baseline_n={f"{b.period}/{b.window_h}h": b.n for b in baseline},
            replay_baseline_n={f"{b.period}/{b.window_h}h": b.n for b in replay_baseline},
        )  # fmt: skip
        return self._block((*live_rows, *replay_rows), baseline, replay_baseline)

    def _block(
        self, rows: Sequence[StatsRow], live: Sequence[BaselineStat],
        replay: Sequence[BaselineStat],
    ) -> SentinelStatsBlock:  # fmt: skip
        """拼块；行数超过上限时保留 n 大的。`live` / `replay` 是两种来源各自的基准。"""
        ordered = sorted(rows, key=lambda row: -row.n)
        cap = self._rules.max_rows
        if len(ordered) > cap:
            _log.warning("outcome_rows_truncated", rows=len(ordered), kept=cap,
                         largest_dropped_n=ordered[cap].n)  # fmt: skip
        return SentinelStatsBlock.model_validate({
            "rule_version": self._rules.rule_version,
            "windows_h": self._rules.windows_h,
            "baseline": [
                {**_rounded(asdict(stat)), "source": source}
                for source, stats in (("live", live), ("replay", replay)) for stat in stats
            ],
            "rows": [
                {**asdict(row), "by_window": [_rounded(asdict(w)) for w in row.by_window]}
                for row in ordered[:cap]
            ],
        })  # fmt: skip


def _check_contract(rules: OutcomeRules) -> None:
    """展示门槛写死在契约里（前后端共用）；规则文件与它对不上时启动就报错，而不是每轮出块被拒。

    Raises:
        RulesError: 门槛或行数上限与契约不符。
    """
    problems = []
    if rules.min_n != SAMPLE_MIN_N:
        problems.append(f"min_n 必须等于契约的 {SAMPLE_MIN_N}")
    if rules.ok_n != SAMPLE_OK_N:
        problems.append(f"ok_n 必须等于契约的 {SAMPLE_OK_N}")
    if rules.max_rows > MAX_STATS_ROWS:
        problems.append(f"max_rows 不能超过契约的 {MAX_STATS_ROWS}")
    ensure(problems, name=DEFAULT_OUTCOMES_FILE)


def build_job(settings: Settings, store: P4Store) -> OutcomesJob:
    """启动时调用一次：读规则文件。

    抛出的异常只让这一个任务停用（记 error 日志），不影响服务启动。

    Raises:
        RulesError: 规则文件读不到、内容有误，或与契约的展示门槛不符。
    """
    folder = settings.p4_rules_dir
    rules = load_outcome_rules(None if folder is None else folder / DEFAULT_OUTCOMES_FILE)
    _check_contract(rules)
    main = load_sentinel_rules(settings.sentinel_rules_path)
    macro = load_macro_sentinel_rules(main, settings.macro_sentinel_rules_path)
    versions = (main.rule_version, macro.rule_version)
    _log.info("outcomes_job_built", rule_version=rules.rule_version, sentinel_versions=versions)
    slack_ms = settings.interval_s * _MS_PER_S // 2
    return OutcomesJob(store, rules, versions, slack_ms=slack_ms)
