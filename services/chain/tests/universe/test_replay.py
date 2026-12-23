"""用合成任务流回放调度器（规格第 14 节「预算」）：上限、配额、429 之后的行为、无饿死、确定性。

24 小时那一条用同比缩小十倍的规则（每次请求贵十倍、地址少十倍，权重 / 分不变）以控制耗时；
默认规则的原始规模另跑冷启动一小时。
"""

from __future__ import annotations

import asyncio
from collections import Counter

import pytest

from chain.testing import NOW_MS, synthetic_address

from .replay import Replay, World, scaled_rules
from .sim import peak_in_window, peaks_by_category

MINUTE_MS = 60_000
HOUR_MS = 60 * MINUTE_MS
SPEC_LIMIT = 1060
STORM = (5 * HOUR_MS, 5 * HOUR_MS + 20 * MINUTE_MS)
LIMITED_AT = [10 * MINUTE_MS, 3 * HOUR_MS, STORM[0] + 10 * MINUTE_MS, 8 * HOUR_MS, 8 * HOUR_MS + 1]
PROFILE_EXTRA = 3
QUOTAS = {"event": 180, "probe": 40, "warm": 240, "tail": 80}
"""热层不在内：它可以借用其他类别没用完的速率（规格 5.1），只受总额度约束。"""


def _storm(now_ms: int) -> float:
    return 4.0 if STORM[0] <= now_ms - NOW_MS < STORM[1] else 0.3


@pytest.fixture(scope="module")
def day() -> Replay:
    """一整天：冷启动普查 → 稳态 → 一段成交风暴，中间注入五次 429（最后两次首尾相接）。"""
    replay = Replay(
        World.create(260, 2_000),
        rules=scaled_rules(10),
        tick_ms=2_000,
        trades_per_s=_storm,
        limit_at=[NOW_MS + at for at in LIMITED_AT],
        profile_extra=PROFILE_EXTRA,
        watch_from_ms=NOW_MS + 2 * HOUR_MS,
    )
    replay.start_from_leaderboard()
    replay.core.queues.set_profiles([synthetic_address(i) for i in range(2_000)])
    asyncio.run(replay.run(24 * HOUR_MS))
    return replay


def _between(replay: Replay, start_ms: int, end_ms: int) -> int:
    return sum(cost for ts, cost, _ in replay.grants if start_ms <= ts < end_ms)


def test_any_60_seconds_stay_within_the_spec_limit(day: Replay) -> None:
    assert 900 < peak_in_window(day.grants) <= SPEC_LIMIT


def test_each_category_stays_within_its_quota(day: Replay) -> None:
    peaks = peaks_by_category(day.grants)
    assert {name: peaks[name] <= quota for name, quota in QUOTAS.items()} == dict.fromkeys(
        QUOTAS, True
    )
    # 画像按一页的基础权重派发，附加权重要拿到响应才知道，所以至多超出这一次的附加部分。
    assert peaks["profile"] == 20 + PROFILE_EXTRA
    assert peaks["event"] == 180  # 风暴里确实顶到了配额


def test_ledger_agrees_with_the_independent_record(day: Replay) -> None:
    minutes = day.budget.drain_minutes()
    assert len(minutes) == 24 * 60
    by_minute: Counter[int] = Counter()
    for ts_ms, cost, _ in day.grants:
        by_minute[ts_ms - ts_ms % MINUTE_MS] += cost
    assert all(minute.used == by_minute[minute.ts_ms] for minute in minutes)
    assert max(minute.peak_60s for minute in minutes) <= SPEC_LIMIT
    assert sum(minute.n_429 for minute in minutes) == len(day.limited) == len(LIMITED_AT)
    storm = [m for m in minutes if STORM[0] <= m.ts_ms - NOW_MS < STORM[1]]
    assert sum(m.dropped for m in storm) > 0


def test_nothing_is_sent_during_the_pause_and_half_speed_follows(day: Replay) -> None:
    for hit_ms, next_ms in zip(day.limited, [*day.limited[1:], day.time.now_ms], strict=True):
        resumed_ms = hit_ms + 5_000
        sent = [ts for ts, _, _ in day.grants if hit_ms < ts < resumed_ms]
        assert sent == []
        half_end_ms = min(resumed_ms + MINUTE_MS, next_ms)
        seconds = (half_end_ms - resumed_ms) / 1000
        assert _between(day, resumed_ms, half_end_ms) <= seconds * 860 / 60 / 2 + 1


def test_back_to_back_429_restart_the_pause(day: Replay) -> None:
    first, second = day.limited[-2:]
    assert 5_000 <= second - first < 12_000
    assert _between(day, second + 1, second + 5_000) == 0
    # 一分钟半速结束后回到全速。
    assert _between(day, second + 2 * MINUTE_MS, second + 4 * MINUTE_MS) > 860


def test_no_layer_starves(day: Replay) -> None:
    """每分钟抽查一次：各层 95% 的地址始终在新鲜度时限之内（含 429 与成交风暴期间）。"""
    assert set(day.age_p95) == {"hot", "warm", "tail"}
    for tier, samples in day.age_p95.items():
        assert len(samples) == 22 * 60
        assert max(ratio for _, ratio in samples) < 1, tier


def test_low_priority_work_still_gets_done(day: Replay) -> None:
    on_board = {synthetic_address(i) for i in range(2_260) if i % 6 != 5}
    assert on_board <= set(day.polls)  # 普查扫完
    # 约每分钟一个画像：没有被单价更低的尾层与普查挤掉。
    assert len(day.profiled) > 0.95 * 24 * 60
    order = [address for _, address in day.profiled]
    assert len(set(order)) == len(order)
    # 不在榜的持仓者全靠成交流发现。
    off_board = [synthetic_address(i) for i in range(5, 120, 6)]
    assert all(address in day.polls for address in off_board)


async def test_cold_start_at_full_scale_with_default_rules() -> None:
    replay = Replay(
        World.create(2_600, 12_000),
        trades_per_s=lambda _: 2.0,
        limit_at=[NOW_MS + 20 * MINUTE_MS],
        profile_extra=0,
    )
    replay.start_from_leaderboard()
    replay.core.queues.set_profiles([synthetic_address(i) for i in range(200)])
    await replay.run(HOUR_MS)
    assert 1_000 < peak_in_window(replay.grants) <= SPEC_LIMIT
    peaks = peaks_by_category(replay.grants)
    assert all(peaks[name] <= quota for name, quota in {**QUOTAS, "profile": 20}.items())
    # 冷启动头两分钟几乎都给普查；最大的持仓者很快就进了热层。
    opening = Counter(category for ts, category, _ in replay.log if ts < NOW_MS + 2 * MINUTE_MS)
    assert opening["cold"] / opening.total() > 0.6
    tiers = dict(replay.core.registry.tier_counts())
    assert 300 <= tiers["hot"] <= 350  # 容量 330，两次重排之间升上来的另计
    assert tiers["warm"] > 1_000


async def test_same_input_replays_to_the_same_schedule() -> None:
    logs = []
    for _ in range(2):
        replay = Replay(
            World.create(130, 600), rules=scaled_rules(20), limit_at=[NOW_MS + 5 * MINUTE_MS]
        )
        replay.start_from_leaderboard()
        await replay.run(20 * MINUTE_MS)
        logs.append((replay.log, replay.grants))
    assert logs[0] == logs[1]
