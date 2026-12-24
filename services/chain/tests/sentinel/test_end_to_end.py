"""整条链路：快照 → 求值 → 去重 / 冷却 / 限量 → 落库 → 块。覆盖抖动、缺数据、重启不重发。"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from typing import Any

from chain.rules.chain_sentinels import CHAIN_RULE_CATS, CHAIN_RULE_IDS
from chain.sentinel import ChainSnapshot, available_kinds, default_registry
from chain.testing import MemoryChainStore, assert_no_full_address
from contract import SentinelEvent, SmartEvent, sentinel_event_id
from contract.samples import (
    build_cex_positions_block,
    build_hl_positions_block,
    build_liq_est_block,
)
from contract.samples.data import GENERATED_MS
from sentinelkit import Candidate, EngineCfg, build_sentinels_block, evaluate_rules, run
from sentinelkit.notify.dispatcher import should_send

from .factories import (
    HOUR_CLOSE,
    MIN,
    NOW,
    H,
    bare,
    cell,
    cex_block,
    consensus,
    hl_block,
    liq_event,
    magnet,
    smart_event,
    snap,
    taker_window,
    wall,
)
from .scenarios import busy_round

REGISTRY = default_registry()


def _limits(cfg: EngineCfg, **changes: int) -> EngineCfg:
    return cfg.model_copy(update={"engine": cfg.engine.model_copy(update=changes)})


class Desk:
    """运行时每一轮做的事：求值、取近期事件（含按键补查）、过引擎、落库。"""

    def __init__(self, cfg: EngineCfg, store: MemoryChainStore | None = None) -> None:
        self.cfg = cfg
        self.store = store or MemoryChainStore()
        self.prev: ChainSnapshot | None = None

    def _recent(self, cands: Sequence[Candidate], now_ms: int) -> tuple[SentinelEvent, ...]:
        window = round(self.cfg.engine.recent_window_h * H)
        found = {e.id: e for e in self.store.sentinel_events(now_ms - window, now_ms + 1)}
        for cand in cands:
            since = now_ms - self.cfg.rule(cand.rule_id).dedup_s * 1_000
            found |= {e.id: e for e in self.store.sentinel_events_by_key(cand.dedup_key, since)}
        return tuple(found.values())

    def step(self, now: ChainSnapshot) -> list[SentinelEvent]:
        cands = evaluate_rules(
            now, self.prev, self.cfg, REGISTRY, ts_ms=now.now_ms, available=available_kinds(now)
        )
        events = run(cands, self._recent(cands, now.now_ms), now.now_ms, self.cfg, REGISTRY)
        self.store.insert_sentinel_events(events)
        self.prev = now
        return events

    def restarted(self) -> Desk:
        """进程重启：库还在，上一轮快照没了。"""
        return Desk(self.cfg, self.store)

    def rule_ids(self) -> list[str]:
        return [e.rule_id for e in self.store.sentinel_events(0, NOW + 1_000 * H)]


def test_busy_round_produces_valid_events(cfg: EngineCfg) -> None:
    desk = Desk(_limits(cfg, max_per_round=50))
    prev, now = busy_round()
    assert desk.step(prev) == []
    events = desk.step(now)
    assert tuple(e.rule_id for e in events) == CHAIN_RULE_IDS
    for event in events:
        assert event.id == sentinel_event_id(event.dedup_key, NOW)
        assert event.cat == CHAIN_RULE_CATS[event.rule_id]
        assert event.rule_version == cfg.rule_version
        assert event.context is None
    block = build_sentinels_block(events, NOW, cfg)
    assert_no_full_address(block)
    assert {c.cat: c.n for c in block.counts_24h if c.n} == {
        "positioning": 7, "market": 3, "system": 1,
    }  # fmt: skip


def test_replay_is_deterministic(cfg: EngineCfg) -> None:
    def once() -> list[str]:
        desk = Desk(cfg)
        return [e.model_dump_json() for snapshot in busy_round() for e in desk.step(snapshot)]

    assert once() == once()


def test_round_cap_keeps_the_more_severe(cfg: EngineCfg) -> None:
    desk = Desk(_limits(cfg, max_per_round=4))
    prev, now = busy_round()
    desk.step(prev)
    events = desk.step(now)
    assert [(e.rule_id, e.severity) for e in events] == [
        ("hl_smart_move", "warn"),
        ("hl_whale_liq", "alert"),
        ("hl_liq_wall_near", "warn"),
        ("cex_batch_state", "warn"),
    ]


def test_hourly_cap_of_information_does_not_block_warnings(cfg: EngineCfg) -> None:
    desk = Desk(_limits(cfg, max_per_hour=2))
    for index in range(4):  # 每个窗口都有大额买入，第三个窗口起被每小时上限挡住
        shift = 15 * index * MIN
        window = taker_window(cell(buy=60.0), end_ms=HOUR_CLOSE + shift)
        desk.step(snap(NOW + shift, big_trades_window=window))
    assert desk.rule_ids() == ["big_taker_trade"] * 2
    at = NOW + 46 * MIN
    events = desk.step(snap(at, hl=hl_block(liqs=[liq_event(ts_ms=at - MIN)], now_ms=at)))
    assert [e.rule_id for e in events] == ["hl_whale_liq"]


def test_persisting_conditions_are_reported_once(cfg: EngineCfg) -> None:
    desk = Desk(_limits(cfg, max_per_round=50))
    prev, now = busy_round()
    desk.step(prev)
    assert len(desk.step(now)) == len(CHAIN_RULE_IDS)
    for minute in range(1, 6):
        same = replace(now, now_ms=NOW + minute * MIN, magnet_label_rounds=3 + minute)
        assert desk.step(same) == [], minute


def test_restart_does_not_resend(cfg: EngineCfg) -> None:
    desk = Desk(_limits(cfg, max_per_round=50))
    prev, now = busy_round()
    desk.step(prev)
    sent = len(desk.step(now))
    again = desk.restarted()
    assert again.step(now) == []  # 同一刻重跑
    fresh = desk.restarted()
    for minute in range(1, 4):
        same = replace(now, now_ms=NOW + minute * MIN, magnet_label_rounds=3 + minute)
        assert fresh.step(same) == []
    assert len(desk.rule_ids()) == sent


def test_restart_between_rounds_keeps_the_dedup_beyond_the_recent_window(cfg: EngineCfg) -> None:
    """同一强平事件 3 天后又出现在列表里（中间重启过）：去重窗口是 30 天，不重发。"""
    desk = Desk(cfg)
    event = liq_event()
    desk.step(snap(NOW - MIN))
    assert len(desk.step(snap(hl=hl_block(liqs=[event])))) == 1
    later = desk.restarted()
    at = NOW + 72 * H
    later.step(snap(at - MIN))
    assert later.step(snap(at, hl=hl_block(liqs=[event], now_ms=at))) == []


def test_flapping_whale_mark_does_not_repeat_or_revive_old_moves(cfg: EngineCfg) -> None:
    """名义额在鲸门槛附近来回：地址的历史动作会从块里消失又回来。"""
    desk = Desk(cfg)
    move = smart_event(tag=None, is_whale=True, d7=None)
    desk.step(snap(NOW - MIN))
    assert len(desk.step(snap(hl=hl_block(smart=[move])))) == 1
    for minute in range(1, 7):
        at = NOW + minute * MIN
        shown = [move] if minute % 2 == 0 else []
        assert desk.step(snap(at, hl=hl_block(smart=shown, now_ms=at))) == []


def test_adjustments_never_exceed_two_an_hour(cfg: EngineCfg) -> None:
    """大户每分钟都在加减仓、每一笔都够格：每个方向一小时一条，其余只在动向列表里。"""
    desk = Desk(cfg)
    desk.step(snap(NOW - MIN))
    shown: list[SmartEvent] = []
    fired: list[tuple[int, int]] = []
    for minute in range(121):
        at = NOW + minute * MIN
        shown += [
            smart_event(1_000 * i + minute, action=action, delta_usd_m=50.0, ts_ms=at - 1_000)
            for i, action in enumerate(("add", "add", "reduce"), start=1)
        ]
        events = desk.step(snap(at, hl=hl_block(smart=shown[-40:], now_ms=at)))
        fired += [(minute, e.dir) for e in events if e.rule_id == "hl_smart_adjust"]
    assert fired == [(0, 1), (0, -1), (60, 1), (60, -1), (120, 1), (120, -1)]


def test_price_flapping_around_a_wall(cfg: EngineCfg) -> None:
    """现价在 0.5% 触发线两侧来回：去重期内只报一次，过期后仍临近才再报。"""
    desk = Desk(cfg)
    dedup_min = cfg.rule("hl_liq_wall_near").dedup_s // 60
    walls = [wall(97_750, short_m=45.0)]
    near, away = 97_300.0, 97_200.0
    for minute in range(dedup_min):
        at = NOW + minute * MIN
        price = near if minute % 2 == 0 else away
        desk.step(snap(at, hl=hl_block(price=price, bins=walls, now_ms=at)))
    assert desk.rule_ids() == ["hl_liq_wall_near"]
    at = NOW + dedup_min * MIN
    assert len(desk.step(snap(at, hl=hl_block(price=near, bins=walls, now_ms=at)))) == 1


def _labels_to_rounds(labels: str) -> list[tuple[str | None, int]]:
    names = {"u": "up", "d": "down", "b": "balanced", ".": None}
    out: list[tuple[str | None, int]] = []
    rounds = 0
    for index, letter in enumerate(labels):
        rounds = 0 if letter == "." else rounds + 1 if labels[index - 1 : index] == letter else 1
        out.append((names[letter], rounds))
    return out


def test_magnet_flapping_around_the_threshold(cfg: EngineCfg) -> None:
    desk = Desk(cfg)
    fired: list[str] = []
    script = "bbbbububuubuuubbuuuu..uuudddd"
    for minute, (label, rounds) in enumerate(_labels_to_rounds(script)):
        at = NOW + minute * MIN
        mag = None if label is None else magnet(label)
        now = snap(at, hl=hl_block(mag=mag, now_ms=at), magnet_label_rounds=rounds)
        fired += [e.dedup_key for e in desk.step(now)]
    assert fired == ["hl_liq_magnet:balanced", "hl_liq_magnet:up", "hl_liq_magnet:down"]


def test_consensus_flapping_around_the_threshold(cfg: EngineCfg) -> None:
    desk = Desk(cfg)
    for step in range(12):
        label: Any = "aligned_long" if step % 2 else "neutral"
        at = NOW + 5 * step * MIN
        z = 1.05 if step % 2 else 0.95
        desk.step(snap(at, cex=cex_block(tilt=consensus(label, z, z), as_of_ms=at)))
    assert desk.rule_ids() == ["cex_tilt_consensus"]


def test_coverage_flapping_is_reported_once_an_hour(cfg: EngineCfg) -> None:
    desk = Desk(cfg)
    for minute in range(60):
        at = NOW + minute * MIN
        phase = minute % 14
        since = None if phase == 0 else at - (phase - 1) * MIN  # 每 14 分钟恢复一次
        desk.step(snap(at, coverage_low_since_ms=since))
    assert desk.rule_ids() == ["chain_data_health"]


def test_missing_blocks_skip_their_rules_and_do_not_revive_stock(cfg: EngineCfg) -> None:
    desk = Desk(_limits(cfg, max_per_round=50))
    prev, now = busy_round()
    desk.step(prev)
    gap = replace(now, hl=None, cex=None, liq_est=None, now_ms=NOW)
    events = desk.step(gap)
    assert [e.rule_id for e in events] == ["big_taker_trade", "chain_data_health"]
    back = replace(now, now_ms=NOW + MIN)
    # 恢复后的第一轮：变化类规则没有可比的上一轮，只有水位类规则照常工作
    assert [e.rule_id for e in desk.step(back)] == ["hl_liq_wall_near"]


def test_a_big_trade_window_reports_each_direction_once(cfg: EngineCfg) -> None:
    """窗口在下一个收完之前每轮都在快照里：每方向只出一条，重启后也不重复；晚到的单元仍算数。"""
    desk = Desk(cfg)
    early = taker_window(cell(buy=60.0), cell(sell=40.0))
    assert [e.dir for e in desk.step(snap(big_trades_window=early))] == [1]
    late = taker_window(cell(buy=70.0), cell(sell=60.0))
    assert [e.dir for e in desk.step(snap(NOW + MIN, big_trades_window=late))] == [-1]
    desk = desk.restarted()
    for minute in range(2, 14):
        assert desk.step(snap(NOW + minute * MIN, big_trades_window=late)) == [], minute
    window = taker_window(cell(buy=60.0), cell(sell=60.0), end_ms=HOUR_CLOSE + 15 * MIN)
    events = desk.step(snap(NOW + 15 * MIN, big_trades_window=window))
    assert [e.dir for e in events] == [1, -1]


def test_first_round_after_start_is_quiet_for_stock(cfg: EngineCfg) -> None:
    _, now = busy_round()
    events = Desk(cfg).step(now)
    assert [e.rule_id for e in events] == ["hl_liq_wall_near", "big_taker_trade"]
    assert Desk(cfg).step(bare()) == []


def test_contract_samples_run_through_the_whole_chain(cfg: EngineCfg) -> None:
    """契约样例是三个块最接近真实的形状：不报错、事件合法、估算带不带模型金额。"""
    hl, cex, liq = build_hl_positions_block(), build_cex_positions_block(), build_liq_est_block()
    before = snap(
        GENERATED_MS - MIN,
        hl=hl.model_copy(update={"smart_events": (), "liq_events": ()}),
        cex=cex,
        liq_est=liq.model_copy(update={"swept": ()}),
    )
    desk = Desk(_limits(cfg, max_per_round=50))
    desk.step(before)
    events = desk.step(snap(GENERATED_MS, hl=hl, cex=cex, liq_est=liq))
    assert "hl_whale_liq" in {e.rule_id for e in events}
    assert_no_full_address(build_sentinels_block(events, GENERATED_MS, cfg))


def test_only_the_rules_marked_for_push_leave_the_desk(cfg: EngineCfg) -> None:
    desk = Desk(_limits(cfg, max_per_round=50))
    prev, now = busy_round()
    desk.step(prev)
    channel = cfg.notify.channels["telegram"]
    pushed = [e.rule_id for e in desk.step(now) if should_send(e, channel, "warn", cfg)]
    assert pushed == ["hl_smart_move", "hl_whale_liq", "hl_liq_wall_near", "cex_batch_state"]
