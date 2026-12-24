"""宏观哨兵接在线上流水线与主循环里（真实的规则、引擎与流式计算器）。

公布前一次提醒、公布后一次总结；在公布前后重启、改期、日历没有或晚到时都不多发、不漏发、不出错；
两份规则文件的事件进同一张表、同一个块。
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Sequence
from contextlib import closing
from typing import Any, cast

import httpx
import pytest

from contract import SentinelEvent, SentinelsBlock, samples
from contract.macro import MacroBlock, MacroEvent
from market.config import Settings
from market.domain import StablecoinCap
from market.notify.dispatcher import should_send
from market.p4.api import CycleCtx, JobResult
from market.p4.macro_watch import MacroWatch
from market.p4.storage import open_p4_store
from market.p4.wiring import connect_p4
from market.rules import MarketRules
from market.rules.macro_sentinels import combined_cfg, load_macro_sentinel_rules
from market.rules.structure_model import StructureRules
from market.runtime.barcache import BarCache
from market.runtime.p2.bootstrap import Bootstrap
from market.runtime.p2.calcs import default_calcs
from market.runtime.p2.live import LiveFrames, LiveParams
from market.runtime.p2.pipeline import P2Inputs, P2Pipeline, P2Result
from market.runtime.p2.runner import Runner
from market.runtime.tuning import Tuning
from market.runtime.wiring import P2Rules
from market.sentinel.types import ChannelCfg, EngineCfg
from market.storage.repo import MarketRepo
from quant.series import Point

from ..sentinel.macro_factories import macro_event
from .conftest import NOW_MS, RELAY, SECRET, Relay
from .p2_fakes import DAY, HOUR, MIN, T0, Outbox, seed_bars
from .test_p4_cycle import MAIN_MS, Job, Stage, no_p4, seeded, with_jobs

RELEASE = T0 + 20 * HOUR + 30 * MIN
CPI = macro_event("cpi", RELEASE, id="cpi")
FOMC = macro_event("fomc", RELEASE + 9 * DAY, id="fomc")


@pytest.fixture
def macro(sentinel_cfg: EngineCfg) -> EngineCfg:
    return load_macro_sentinel_rules(sentinel_cfg)


class Terminal:
    """一条线上流水线与它的日历记忆；`restart` 相当于重启进程，只剩库里的东西。"""

    def __init__(self, repo: MarketRepo, rules: P2Rules) -> None:
        self.repo, self.rules = repo, rules
        seed_bars(repo, 1440)  # 含「未来」的条：谁偷看谁露馅

    def restart(self, now_ms: int) -> None:
        cfg, symbol, structure = self.rules.sentinels, "BTC", self.rules.structure
        params = LiveParams(
            perp_start_ms=lambda now: now - 30 * DAY, side_window_days=45,
            htf_limits={"1d": 400, "1w": 200}, dvol_stale_ms=HOUR,
        )  # fmt: skip
        self.pipeline = P2Pipeline(
            Runner(default_calcs(), structure, cfg, symbol, macro=self.rules.macro), self.repo,
            LiveFrames(self.repo, structure, symbol, BarCache(self.repo), params),
        )  # fmt: skip
        bench = Bootstrap(Runner(default_calcs(), structure, cfg, symbol), self.repo, Tuning())
        restored = bench.restore(now_ms)
        assert restored is not None
        self.pipeline.adopt(restored)
        self.watch = MacroWatch(open_p4_store(self.repo, symbol, now_ms))

    def calendar(self, now_ms: int, *events: MacroEvent) -> None:
        """P4 出了一份宏观块。"""
        block = samples.build_macro_block().model_copy(update={"events": events})
        self.watch.note(block, now_ms)

    def round(self, now_ms: int) -> P2Result:
        result = self.pipeline.run(P2Inputs(now_ms, 97_000.0, macro_events=self.watch.events))
        assert result.failed == ()
        return result

    def fired(self, now_ms: int) -> list[str]:
        """跑一轮，返回这一轮新出的宏观事件的规则名。"""
        return [e.rule_id for e in self.round(now_ms).new_events if e.rule_id.startswith("macro_")]

    def titles(self) -> list[str]:
        events = self.repo.sentinel_events(0, 2**60)
        return [e.title for e in events if e.rule_id.startswith("macro_")]


@pytest.fixture
def terminal(
    repo: MarketRepo, structure_rules: StructureRules, sentinel_cfg: EngineCfg, macro: EngineCfg
) -> Terminal:
    return Terminal(repo, P2Rules(structure_rules, sentinel_cfg, macro))


# ---------------------------------------------------------------- 一次提醒、一次总结
def test_one_reminder_and_one_summary_in_the_shared_table_and_block(
    terminal: Terminal, sentinel_cfg: EngineCfg, macro: EngineCfg
) -> None:
    terminal.restart(RELEASE - 40 * MIN)
    terminal.calendar(RELEASE - 40 * MIN, CPI, FOMC)
    fired = {at: terminal.fired(RELEASE + at * MIN) for at in (-31, -29, -28, -1, 1, 14, 15, 16)}
    assert {at: rules for at, rules in fired.items() if rules} == {
        -29: ["macro_upcoming"], 15: ["macro_reaction"],
    }  # fmt: skip

    block = cast(SentinelsBlock, terminal.round(RELEASE + 17 * MIN).blocks["sentinels"])
    shown = [e for e in block.events if e.rule_id.startswith("macro_")]
    assert [(e.rule_id, e.cat, e.severity) for e in shown] == [
        ("macro_reaction", "market", "info"), ("macro_upcoming", "market", "warn"),
    ]  # fmt: skip
    assert {e.rule_version for e in shown} == {macro.rule_version}
    assert block.rule_version == sentinel_cfg.rule_version  # 块的版本仍是主规则文件的
    stored = terminal.repo.sentinel_events(RELEASE + 17 * MIN - DAY, 2**60)
    counts = {row.cat: row.n for row in block.counts_24h}
    assert counts["market"] == sum(e.cat == "market" for e in stored) >= 2
    assert shown[1].id in [e.id for e in block.important]


def test_the_summary_uses_only_closed_bars_after_the_release(terminal: Terminal) -> None:
    terminal.restart(RELEASE - 5 * MIN)
    terminal.calendar(RELEASE - 5 * MIN, CPI)
    late = terminal.repo.bars_1m("binance", "perp", "BTC", RELEASE, RELEASE + 15 * MIN)
    (event,) = [
        e for e in terminal.round(RELEASE + 15 * MIN + 20_000).new_events
        if e.rule_id == "macro_reaction"
    ]  # fmt: skip
    change = (late[-1].close / late[0].open - 1) * 100
    assert f"涨跌 {change:+.2f}%" in event.lines[0]
    assert event.price == 97_000.0


# ---------------------------------------------------------------- 重启
def test_restart_just_before_the_release_repeats_nothing_and_loses_nothing(
    terminal: Terminal,
) -> None:
    terminal.restart(RELEASE - 20 * MIN)
    terminal.calendar(RELEASE - 20 * MIN, CPI, FOMC)
    assert terminal.fired(RELEASE - 19 * MIN) == ["macro_upcoming"]
    terminal.restart(RELEASE - 2 * MIN)  # 记忆从库里来：不必等下一份宏观块
    assert terminal.fired(RELEASE - 2 * MIN) == []
    terminal.calendar(RELEASE + MIN, FOMC)  # 到点之后的块里已经没有它
    assert terminal.fired(RELEASE + 16 * MIN) == ["macro_reaction"]


def test_first_start_inside_the_reminder_window_still_reminds(terminal: Terminal) -> None:
    terminal.restart(RELEASE - 3 * MIN)
    terminal.calendar(RELEASE - 3 * MIN, CPI)
    assert terminal.fired(RELEASE - 2 * MIN) == ["macro_upcoming"]


@pytest.mark.parametrize(
    ("down_min", "expected"), [(3, ["macro_reaction"]), (59, ["macro_reaction"]), (61, [])]
)
def test_restart_just_after_the_release_catches_up_within_the_hour(
    terminal: Terminal, down_min: int, expected: list[str]
) -> None:
    terminal.restart(RELEASE - 10 * MIN)
    terminal.calendar(RELEASE - 10 * MIN, CPI, FOMC)
    terminal.round(RELEASE - 9 * MIN)
    terminal.restart(RELEASE + down_min * MIN)
    terminal.calendar(RELEASE + down_min * MIN, FOMC)
    first = max(down_min, 16)
    assert terminal.fired(RELEASE + first * MIN) == expected
    terminal.restart(RELEASE + (first + 1) * MIN)  # 再重启一次也不补第二条
    assert terminal.fired(RELEASE + (first + 1) * MIN) == []


# ---------------------------------------------------------------- 改期、日历没有或晚到
def test_an_event_moved_between_two_rounds_is_announced_again_and_summed_up_once(
    terminal: Terminal,
) -> None:
    terminal.restart(RELEASE - 20 * MIN)
    terminal.calendar(RELEASE - 20 * MIN, CPI, FOMC)
    assert terminal.fired(RELEASE - 19 * MIN) == ["macro_upcoming"]
    moved = CPI.model_copy(update={"ts_ms": RELEASE + 90 * MIN})
    terminal.calendar(RELEASE - 18 * MIN, moved, FOMC)
    assert terminal.fired(RELEASE - 17 * MIN) == []
    assert terminal.fired(RELEASE + 16 * MIN) == []  # 旧时刻什么也没公布，不总结
    assert terminal.fired(RELEASE + 61 * MIN) == ["macro_upcoming"]
    assert terminal.fired(RELEASE + 106 * MIN) == ["macro_reaction"]
    assert len(set(terminal.titles())) == 3


def test_a_missing_or_late_calendar_keeps_the_rules_silent_and_says_so_once(
    terminal: Terminal, caplog: pytest.LogCaptureFixture
) -> None:
    terminal.restart(RELEASE - 25 * MIN)
    with caplog.at_level(logging.INFO, logger="market.runtime.p2.macro_feed"):
        assert [terminal.fired(RELEASE - at * MIN) for at in (25, 24, 23)] == [[], [], []]
        said = [r for r in caplog.records if r.name == "market.runtime.p2.macro_feed"]
        assert [r.getMessage() for r in said] == ["macro_sentinels_idle"]
        terminal.calendar(RELEASE - 22 * MIN, CPI)  # P4 晚到：下一轮照样提醒
        assert terminal.fired(RELEASE - 21 * MIN) == ["macro_upcoming"]


def test_a_gap_in_the_minutes_delays_the_summary_until_it_is_filled(
    terminal: Terminal, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = terminal.repo.bars_1m

    def holed(venue: Any, market: Any, symbol: str, start_ms: int, end_ms: int) -> Sequence[Any]:
        rows = real(venue, market, symbol, start_ms, end_ms)
        return tuple(bar for bar in rows if bar.open_ms != RELEASE + 7 * MIN)

    terminal.restart(RELEASE - 5 * MIN)
    terminal.calendar(RELEASE - 5 * MIN, CPI)
    monkeypatch.setattr(terminal.repo, "bars_1m", holed)
    assert terminal.fired(RELEASE + 16 * MIN) == []
    assert terminal.fired(RELEASE + 17 * MIN) == []
    monkeypatch.setattr(terminal.repo, "bars_1m", real)  # 主循环把缺的条补回来了
    assert terminal.fired(RELEASE + 18 * MIN) == ["macro_reaction"]


# ---------------------------------------------------------------- 日度数据
def test_daily_rules_report_each_day_once_across_restarts_and_never_push_by_default(
    terminal: Terminal, sentinel_cfg: EngineCfg, macro: EngineCfg
) -> None:
    last = T0 - DAY  # 昨天：已经过完；四小时后链上与稳定币两边都过了发布延迟
    now_ms = T0 + 20 * HOUR
    terminal.restart(now_ms)
    store = open_p4_store(terminal.repo, "BTC", now_ms)
    loss = [Point(last - i * DAY, now_ms - HOUR, 2e9 if i == 0 else 4e8, None) for i in range(95)]
    store.insert_points({"onchain.loss_usd": loss})
    terminal.repo.upsert_stablecoin_caps(
        [StablecoinCap(last - i * DAY, 3e11 * (1.02 if i == 0 else 1.0)) for i in range(12)]
    )

    def daily(at_ms: int) -> list[SentinelEvent]:
        wanted = ("onchain_loss", "stablecoin_shift")
        return [e for e in terminal.round(at_ms).new_events if e.rule_id in wanted]

    first = daily(now_ms)  # 还没有日历：两条照样能算
    assert [e.rule_id for e in first] == ["onchain_loss", "stablecoin_shift"]
    assert {(e.severity, e.cat, e.rule_version) for e in first} == {
        ("info", "market", macro.rule_version)
    }
    both = combined_cfg(sentinel_cfg, macro)
    assert not any(
        should_send(e, ChannelCfg(min_severity=None, cats=None), "info", both) for e in first
    )
    assert daily(now_ms + MIN) == []
    terminal.restart(now_ms + 2 * MIN)  # 重启后记忆只剩库里的事件
    assert daily(now_ms + 3 * MIN) == []


# ---------------------------------------------------------------- 主循环里（P4 真的接上）
@pytest.fixture
async def stage(
    clean_env: pytest.MonkeyPatch, tmp_path: Any, rules: MarketRules, relay: Relay,
    structure_rules: StructureRules, sentinel_cfg: EngineCfg, macro: EngineCfg,
) -> AsyncIterator[Stage]:  # fmt: skip
    clean_env.setenv("RELAY_INGEST_SECRET", SECRET)
    clean_env.setenv("RELAY_INGEST_URL", RELAY)
    clean_env.setenv("MARKET_STATUS_PATH", str(tmp_path / "market.status.json"))
    p2_rules = P2Rules(structure_rules, sentinel_cfg, macro)
    async with httpx.AsyncClient() as client:
        made = Stage(Settings(), rules, p2_rules, relay, client)
        yield made
        for link in made.links:
            await link.aclose()


def calendar_job(*events: MacroEvent) -> Job:
    """把日历补进本轮的宏观块（真实的宏观任务平时做的事）。"""

    def act(ctx: CycleCtx) -> JobResult:
        block = ctx.blocks.get("macro")
        if not isinstance(block, MacroBlock):
            return JobResult()
        return JobResult(patched={"macro": block.model_copy(update={"events": events})})

    return Job("macro", act)


async def test_the_calendar_of_one_cycle_reminds_in_the_next(
    stage: Stage, monkeypatch: pytest.MonkeyPatch
) -> None:
    soon = macro_event("nfp", NOW_MS + 20 * MIN, id="nfp")
    with_jobs(monkeypatch, calendar_job(soon))
    outbox = Outbox()
    with closing(seeded()) as store:
        service, clock = stage.open(store, connect_p4)
        assert service.p2 is not None
        service.p2.submit = outbox
        for _ in range(4):
            assert (await service.run_cycle()).ok
            clock.advance(MAIN_MS)
    payload = stage.relay.last("sentinels")["payload"]
    (event,) = [e for e in payload["events"] if e["rule_id"] == "macro_upcoming"]
    assert event["ts_ms"] == NOW_MS + MAIN_MS  # P2 在 P4 之前跑：第一轮的日历第二轮才用上
    assert event["rule_version"] == "macro-sentinel-rules-v2"
    assert outbox.rules.count("macro_upcoming") == 1  # 走原来的推送入口，只交一次


async def test_without_p4_the_rules_stay_silent(
    stage: Stage, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO), closing(seeded()) as store:
        await stage.play(store, no_p4, cycles=3)
    rules = {e["rule_id"] for e in stage.relay.last("sentinels")["payload"]["events"]}
    assert not {rule for rule in rules if rule.startswith("macro_")}
    said = [r for r in caplog.records if r.getMessage() == "macro_sentinels_idle"]
    assert len(said) == 1
