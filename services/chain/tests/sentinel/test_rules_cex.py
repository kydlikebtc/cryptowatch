"""CEX 估算类规则：新批次、批次状态、跨所倾向。"""

from __future__ import annotations

from typing import Any

import pytest

from chain.sentinel import default_registry
from contract import CexPositionsBlock
from sentinelkit import Candidate, EngineCfg

from .factories import (
    HOUR_CLOSE,
    MIN,
    NOW,
    PRICE,
    H,
    batch,
    cex_block,
    consensus,
    snap,
)

PREV = NOW - MIN


def _run(
    rule_id: str, cfg: EngineCfg, now: CexPositionsBlock, prev: CexPositionsBlock | None
) -> list[Candidate]:
    evaluate = default_registry().get(rule_id).evaluate
    return evaluate(snap(cex=now), snap(PREV, cex=prev), cfg.rule(rule_id))


# ---------------------------------------------------------------- cex_batch_new
@pytest.mark.parametrize(
    ("side", "direction", "word"), [("long", 1, "多头"), ("short", -1, "空头")]
)
def test_new_batch(cfg: EngineCfg, side: str, direction: int, word: str) -> None:
    item = batch(side=side)
    [cand] = _run("cex_batch_new", cfg, cex_block([item]), cex_block())
    assert (cand.dir, cand.severity, cand.price) == (direction, "info", PRICE)
    assert cand.dedup_key == f"cex_batch_new:{item.id}"
    assert cand.title == f"币安出现新的{word}批次（估算）"
    assert "不少于 1,234 BTC" in cand.lines[0]
    assert "96,900 – 97,400" in cand.lines[1]
    assert "不是逐户持仓" in cand.lines[2]


def test_cross_venue_and_resonance_are_mentioned(cfg: EngineCfg) -> None:
    item = batch(cross_venue=True, hl_resonance=True)
    [cand] = _run("cex_batch_new", cfg, cex_block([item]), cex_block())
    assert dict(cand.kv)["跨所同向"] == "是"
    assert dict(cand.kv)["HL 成本带重叠"] == "是"
    [cand] = _run("cex_batch_new", cfg, cex_block([batch()]), cex_block())
    assert dict(cand.kv)["HL 成本带重叠"] == "—"


def test_batches_of_unknown_direction_are_never_reported(cfg: EngineCfg) -> None:
    assert _run("cex_batch_new", cfg, cex_block([batch(side="unknown")]), cex_block()) == []
    gone = batch(
        side="unknown", status="cleared", status_label="已出清", cleared_reason="flat",
        first_ms=HOUR_CLOSE - 9 * H, status_since_ms=HOUR_CLOSE,
    )  # fmt: skip
    was = batch(side="unknown", first_ms=HOUR_CLOSE - 9 * H)
    assert _run("cex_batch_state", cfg, cex_block([gone]), cex_block([was])) == []


def test_known_batches_are_not_new(cfg: EngineCfg) -> None:
    assert _run("cex_batch_new", cfg, cex_block([batch()]), cex_block([batch()])) == []


def test_an_older_batch_moving_into_the_top_list_is_not_new(cfg: EngineCfg) -> None:
    """块里每所只列规模最大的几个：有批次退场时，老批次会挤进列表。"""
    old = batch(first_ms=HOUR_CLOSE - 7 * H, status_since_ms=HOUR_CLOSE - 5 * H)
    assert _run("cex_batch_new", cfg, cex_block([old]), cex_block()) == []


@pytest.mark.parametrize("state", ["warming", "disabled"])
def test_batches_shown_when_a_venue_comes_online_are_stock(cfg: EngineCfg, state: str) -> None:
    before = cex_block(states={"binance": state})
    hit = batch(status="stopping_out", status_label="疑似止损", status_since_ms=HOUR_CLOSE)
    assert _run("cex_batch_new", cfg, cex_block([batch()]), before) == []
    assert _run("cex_batch_state", cfg, cex_block([hit]), before) == []
    # 其余场所不受影响
    assert len(_run("cex_batch_new", cfg, cex_block([batch("okx")]), before)) == 1


# ---------------------------------------------------------------- cex_batch_state
OLD = HOUR_CLOSE - 9 * H


def _moved(status: str, label: str, **overrides: Any) -> Any:
    fields = {
        "first_ms": OLD, "status": status, "status_label": label, "status_since_ms": HOUR_CLOSE,
        "retained_pct": 62.0, **overrides,
    }  # fmt: skip
    return batch(**fields)


@pytest.mark.parametrize(
    ("status", "label", "reason", "phrase"),
    [
        ("stopping_out", "疑似止损", None, "不利一侧"),
        ("taking_profit", "获利止盈中", None, "有利一侧"),
        ("back_to_cost", "回本解套中", None, "回到成本区"),
        ("cleared", "已出清", "stop", "止损"),
        ("cleared", "已出清", "profit", "止盈"),
        ("cleared", "已出清", "flat", "平出"),
    ],
)
def test_entering_a_reported_state(
    cfg: EngineCfg, status: str, label: str, reason: str | None, phrase: str
) -> None:
    was = batch(first_ms=OLD, status="underwater_holding", status_label="浮亏扛单")
    now = _moved(status, label, cleared_reason=reason)
    [cand] = _run("cex_batch_state", cfg, cex_block([now]), cex_block([was]))
    assert (cand.dir, cand.severity) == (-1, "warn")
    assert cand.dedup_key == f"cex_batch_state:{now.id}:{status}"
    assert cand.title == f"币安多头批次：{label}（估算）"
    assert "由「浮亏扛单」变为" in cand.lines[0]
    assert phrase in cand.lines[1]
    assert "62%" in cand.lines[2]


def test_short_batches_unwind_upwards(cfg: EngineCfg) -> None:
    was = batch(side="short", first_ms=OLD, status="contested", status_label="成本区内博弈")
    now = _moved("taking_profit", "获利止盈中", side="short", retained_pct=None, pnl_pct=None)
    [cand] = _run("cex_batch_state", cfg, cex_block([now]), cex_block([was]))
    assert cand.dir == 1
    assert "留存 —" in cand.lines[2]


@pytest.mark.parametrize(
    "status",
    ["underwater_holding", "underwater_reducing", "in_profit_holding", "in_profit_reduced",
     "contested", "fresh"],
)  # fmt: skip
def test_other_states_are_not_reported(cfg: EngineCfg, status: str) -> None:
    was = batch(first_ms=OLD, status="taking_profit", status_label="获利止盈中")
    found = _run("cex_batch_state", cfg, cex_block([_moved(status, "其他")]), cex_block([was]))
    assert found == []


def test_same_state_is_not_repeated(cfg: EngineCfg) -> None:
    now = _moved("taking_profit", "获利止盈中")
    assert _run("cex_batch_state", cfg, cex_block([now]), cex_block([now])) == []


def test_unseen_batch_counts_only_if_the_state_just_changed(cfg: EngineCfg) -> None:
    just = _moved("taking_profit", "获利止盈中")
    [cand] = _run("cex_batch_state", cfg, cex_block([just]), cex_block())
    assert "变为" not in cand.lines[0]
    stale = _moved("taking_profit", "获利止盈中", status_since_ms=HOUR_CLOSE - H)
    assert _run("cex_batch_state", cfg, cex_block([stale]), cex_block()) == []


# ---------------------------------------------------------------- cex_tilt_consensus
@pytest.mark.parametrize(
    ("label", "z", "direction", "title"),
    [
        ("aligned_long", (1.4, 1.2), 1, "币安与 OKX 大户持仓同向偏多"),
        ("aligned_short", (-1.4, -1.2), -1, "币安与 OKX 大户持仓同向偏空"),
        ("split", (1.4, -1.2), 0, "币安与 OKX 大户持仓方向相反"),
    ],
)
def test_consensus_changes(
    cfg: EngineCfg, label: Any, z: tuple[float, float], direction: int, title: str
) -> None:
    now = cex_block(tilt=consensus(label, *z))
    [cand] = _run("cex_tilt_consensus", cfg, now, cex_block())
    assert (cand.dir, cand.severity, cand.title) == (direction, "info", title)
    assert cand.dedup_key == f"cex_tilt_consensus:{label}"
    assert f"币安 {z[0]:+.2f}" in cand.lines[0]
    assert "比例" in cand.lines[1]
    assert dict(cand.kv)["上一状态"] == "没有共识"


@pytest.mark.parametrize(
    ("now", "prev"),
    [
        ("neutral", "aligned_long"),  # 回到中性不报
        ("aligned_long", "aligned_long"),  # 没变
        (None, "aligned_long"),  # 缺一所的 z 值
        ("aligned_long", None),  # 上一轮缺数据：不知道是不是变化
    ],
)
def test_consensus_stays_quiet(cfg: EngineCfg, now: Any, prev: Any) -> None:
    current, before = cex_block(tilt=consensus(now, 1.4, 1.2)), cex_block(tilt=consensus(prev))
    assert _run("cex_tilt_consensus", cfg, current, before) == []


def test_texts_never_call_the_cohort_smart_money(cfg: EngineCfg) -> None:
    now = cex_block([batch()], tilt=consensus("aligned_long", 1.4, 1.2))
    for rule_id in ("cex_batch_new", "cex_tilt_consensus"):
        for cand in _run(rule_id, cfg, now, cex_block()):
            assert "聪明钱" not in str(cand)
            assert "真实持仓" not in str(cand)
