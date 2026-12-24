"""宏观规则经真实引擎出事件：类别、自己的规则版本、两份规则文件互不串号；文案的通用约束。"""

from __future__ import annotations

from typing import Any

import pytest

from market.sentinel.engine import build_sentinels_block, evaluate_rules, run
from market.sentinel.macro_registry import macro_registry
from market.sentinel.types import Candidate, EngineCfg

from .factories import MIN, candidate
from .macro_factories import CHECKED, RELEASE, macro_cfg, macro_event, macro_snapshot, release_bars
from .test_rules_all import INSTRUCTION_WORDS, LINE_MAX, TITLE_MAX

MACRO = macro_cfg()
STATES: tuple[dict[str, Any], ...] = (
    {}, {"verified": False}, {"tentative": True}, {"verified": False, "tentative": True},
    {"verified": False, "verified_ms": CHECKED},
)  # fmt: skip


def candidates(ts_ms: int, **state: Any) -> list[Candidate]:
    events = (
        macro_event("cpi", **state), macro_event("nfp"), macro_event("pce", **state),
        macro_event("gdp"), macro_event("ppi"),
    )  # fmt: skip
    now = macro_snapshot(ts_ms, events, [release_bars()])
    return evaluate_rules(now, None, MACRO, macro_registry())


def test_events_carry_the_macro_version_and_the_market_category(cfg: EngineCfg) -> None:
    now_ms = RELEASE - 30 * MIN
    (event,) = run(candidates(now_ms), [], now_ms, MACRO, context="4H 箱体内")
    assert (event.rule_id, event.cat, event.severity) == ("macro_upcoming", "market", "warn")
    assert event.rule_version == "macro-sentinel-rules-v2"
    assert event.context == "4H 箱体内"
    (other,) = run([candidate("price_spike", "up:1")], [event], now_ms, cfg)
    assert other.rule_version == cfg.rule_version
    assert run(candidates(now_ms), [event], now_ms + MIN, MACRO) == []  # 每个事件一次


def test_neither_group_can_emit_the_other_groups_rules(cfg: EngineCfg) -> None:
    now_ms = RELEASE - 30 * MIN
    assert run(candidates(now_ms), [], now_ms, cfg) == []
    assert run([candidate("price_spike", "up:1")], [], now_ms, MACRO) == []


def test_both_kinds_of_event_share_one_block(cfg: EngineCfg) -> None:
    now_ms = RELEASE + 15 * MIN
    macro = run(candidates(now_ms), [], now_ms, MACRO)
    early = run(candidates(RELEASE - MIN), [], RELEASE - MIN, MACRO)
    spike = run([candidate("price_spike", "up:1")], [], now_ms, cfg)
    block = build_sentinels_block((*macro, *early, *spike), now_ms, cfg)
    assert {event.rule_id for event in block.events} == {
        "macro_upcoming", "macro_reaction", "price_spike",
    }  # fmt: skip
    assert {count.cat: count.n for count in block.counts_24h}["market"] == 3
    assert {event.rule_id for event in block.important} == {"macro_upcoming", "price_spike"}
    assert block.rule_version == cfg.rule_version


@pytest.mark.parametrize("state", STATES)
@pytest.mark.parametrize("ts_ms", [RELEASE - 7 * MIN, RELEASE + 20 * MIN])
def test_wording_is_short_descriptive_and_carries_the_schedule_state(
    ts_ms: int, state: dict[str, Any]
) -> None:
    doubtful = bool(state) and "verified_ms" not in state  # 对照过年度日程的不算存疑
    (cand,) = candidates(ts_ms, **state)
    assert len(cand.title) <= TITLE_MAX, cand.title
    assert all(0 < len(line) <= LINE_MAX for line in cand.lines), cand.lines
    assert 1 <= len(cand.lines) <= 4
    keys = [key for key, _ in cand.kv]
    assert len(set(keys)) == len(keys)
    assert dict(cand.kv)["日程"].startswith("未校验" if doubtful else "已校验")
    texts = [cand.title, *cand.lines, *(part for pair in cand.kv for part in pair)]
    assert any("日程未校验" in line for line in cand.lines) is doubtful
    for text in texts:
        assert text == text.strip()
        assert "\n" not in text
        assert not [word for word in INSTRUCTION_WORDS if word in text], text
