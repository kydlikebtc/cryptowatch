"""阶段停留：何时算连续、何时算进入、什么时候说不清进入时刻。"""

from __future__ import annotations

import dataclasses
import logging
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from contract import Exchange, SqueezeCandidate, SqueezeRules, StageCode
from squeeze.candidate import build_candidate
from squeeze.domain import DeepRow
from squeeze.scoring import ScoreInput
from squeeze.spells import follow_stages, track_stages, understated
from squeeze.storage import SqueezeRepo, StageSpell, create_db_engine
from squeeze.testing import make_market

NOW = 1_800_000_000_000
MIN_MS = 60_000
GAP = 30


def _cand(
    rules: SqueezeRules, sym: str, stage: StageCode, exchange: Exchange = "binance"
) -> SqueezeCandidate:
    market = make_market(exchange, sym)
    deep = DeepRow(exchange=exchange, inst_id=market.inst_id)
    base = build_candidate(market, deep, True, rules, updated_ms=NOW)
    return base.model_copy(update={"stage_code": stage})


def _spell(
    cand: SqueezeCandidate, stage: StageCode, *, entered_ms: int | None, seen_min_ago: float
) -> StageSpell:
    return StageSpell(
        exchange=cand.exchange,
        inst_id=cand.inst_id,
        stage_code=stage,
        entered_ms=entered_ms,
        last_seen_ms=NOW - int(seen_min_ago * MIN_MS),
    )


def test_staying_in_a_stage_keeps_the_entered_time(rules: SqueezeRules) -> None:
    cand = _cand(rules, "AAA", "STEALTH")
    old = _spell(cand, "STEALTH", entered_ms=NOW - 999_999, seen_min_ago=10)
    got = track_stages({"binance": [cand]}, [old], now_ms=NOW, gap_min=GAP)
    assert got.entries == {}
    assert got.baselines == ()
    (spell,) = got.spells
    assert (spell.stage_code, spell.entered_ms, spell.last_seen_ms) == (
        "STEALTH",
        NOW - 999_999,
        NOW,
    )
    (stamped,) = got.stamp([cand])
    assert stamped.stage_entered_ms == NOW - 999_999


def test_moving_to_another_stage_is_an_entry_from_the_previous_one(rules: SqueezeRules) -> None:
    cand = _cand(rules, "AAA", "IGNITE")
    old = _spell(cand, "WATCH", entered_ms=None, seen_min_ago=10)
    got = track_stages({"binance": [cand]}, [old], now_ms=NOW, gap_min=GAP)
    assert got.entries == {cand_key(cand): "WATCH"}
    assert got.spells[0].entered_ms == NOW  # 之前那段不知道何时开始，这次换阶段是亲眼看到的


def cand_key(cand: SqueezeCandidate) -> tuple[str, str]:
    return cand.exchange, cand.inst_id


def test_contract_first_seen_while_the_exchange_was_being_watched(rules: SqueezeRules) -> None:
    known, fresh = _cand(rules, "OLD", "WATCH"), _cand(rules, "NEW", "STEALTH")
    old = _spell(known, "WATCH", entered_ms=NOW - 5, seen_min_ago=10)
    got = track_stages({"binance": [known, fresh]}, [old], now_ms=NOW, gap_min=GAP)
    assert got.entries == {cand_key(fresh): None}
    assert {s.inst_id: s.entered_ms for s in got.spells} == {"OLDUSDT": NOW - 5, "NEWUSDT": NOW}


@pytest.mark.parametrize(
    ("missed_min", "continuous"),
    # 按整分钟比：每轮的开始时刻会漂几毫秒到几秒，正好漏两轮（30 分钟）不该因此算中断。
    [(30.0, True), (30.9, True), (31.0, False), (600.0, False)],
)
def test_contract_missing_for_a_while(
    rules: SqueezeRules, missed_min: float, continuous: bool
) -> None:
    """单个合约没被深扫到：没超过容忍时长算一直都在，超过了算重新进入（来源不明）。"""
    steady, blinking = _cand(rules, "OLD", "WATCH"), _cand(rules, "AAA", "STEALTH")
    known = [
        _spell(steady, "WATCH", entered_ms=NOW - 5, seen_min_ago=10),
        _spell(blinking, "STEALTH", entered_ms=NOW - 77, seen_min_ago=missed_min),
    ]
    got = track_stages({"binance": [steady, blinking]}, known, now_ms=NOW, gap_min=GAP)
    entered = {s.inst_id: s.entered_ms for s in got.spells}["AAAUSDT"]
    if continuous:
        assert (got.entries, entered) == ({}, NOW - 77)
    else:
        assert (got.entries, entered) == ({cand_key(blinking): None}, NOW)


def test_stale_stage_is_not_reported_as_the_previous_one(rules: SqueezeRules) -> None:
    """断档太久的旧阶段说明不了这次从哪儿来。"""
    steady, cand = _cand(rules, "OLD", "WATCH"), _cand(rules, "AAA", "IGNITE")
    known = [
        _spell(steady, "WATCH", entered_ms=NOW - 5, seen_min_ago=10),
        _spell(cand, "STEALTH", entered_ms=NOW - 77, seen_min_ago=45),
    ]
    got = track_stages({"binance": [steady, cand]}, known, now_ms=NOW, gap_min=GAP)
    assert got.entries == {cand_key(cand): None}


def test_first_round_ever_does_not_invent_an_entered_time(rules: SqueezeRules) -> None:
    """升级后的第一轮：看到的阶段都可能早就开始了，不知道就说不知道，也不当成「刚进入」。"""
    cands = [_cand(rules, "AAA", "STEALTH"), _cand(rules, "BBB", "WATCH")]
    got = track_stages({"binance": cands}, [], now_ms=NOW, gap_min=GAP)
    assert got.entries == {}
    assert [s.entered_ms for s in got.spells] == [None, None]
    assert all(c.stage_entered_ms is None for c in got.stamp(cands))
    (baseline,) = got.baselines
    assert (baseline.exchange, baseline.reason, baseline.last_round_ms) == (
        "binance",
        "no_history",
        None,
    )
    assert (baseline.contracts, baseline.active) == (2, 1)

    # 之后一直待在里面也仍然不明；换了阶段才有确切时刻。
    later = track_stages({"binance": cands}, got.spells, now_ms=NOW + 10 * MIN_MS, gap_min=GAP)
    assert later.entries == {}
    assert later.spells[0].entered_ms is None


def test_long_outage_starts_over_without_entries(rules: SqueezeRules) -> None:
    """停机超过容忍时长：期间换没换过阶段都不知道，整所重新起算。"""
    same, moved = _cand(rules, "AAA", "STEALTH"), _cand(rules, "BBB", "IGNITE")
    known = [
        _spell(same, "STEALTH", entered_ms=NOW - 5, seen_min_ago=31),
        _spell(moved, "WATCH", entered_ms=NOW - 5, seen_min_ago=31),
    ]
    got = track_stages({"binance": [same, moved]}, known, now_ms=NOW, gap_min=GAP)
    assert got.entries == {}
    assert [s.entered_ms for s in got.spells] == [None, None]
    assert (got.baselines[0].reason, got.baselines[0].last_round_ms) == (
        "interrupted",
        NOW - 31 * MIN_MS,
    )


def test_exchanges_are_independent_and_absent_ones_untouched(rules: SqueezeRules) -> None:
    """只给成功的那一所：另一所（本轮整体失败）的记录不在写入清单里。"""
    ours, other = _cand(rules, "AAA", "STEALTH"), _cand(rules, "AAA", "STEALTH", "okx")
    known = [
        _spell(ours, "WATCH", entered_ms=1, seen_min_ago=10),
        _spell(other, "WATCH", entered_ms=1, seen_min_ago=60),
    ]
    got = track_stages({"binance": [ours]}, known, now_ms=NOW, gap_min=GAP)
    assert [s.exchange for s in got.spells] == ["binance"]
    assert got.entries == {cand_key(ours): "WATCH"}
    both = track_stages({"binance": [ours], "okx": [other]}, known, now_ms=NOW, gap_min=GAP)
    assert both.entries == {cand_key(ours): "WATCH"}  # 另一所断档 60 分钟，自己重新起算
    assert [b.exchange for b in both.baselines] == ["okx"]


def test_zero_gap_means_every_round_starts_over(rules: SqueezeRules) -> None:
    """旧规则文件没有这一项（默认 0）：从不宣称知道进入时刻。"""
    cand = _cand(rules, "AAA", "STEALTH")
    old = _spell(cand, "STEALTH", entered_ms=NOW - 5, seen_min_ago=10)
    got = track_stages({"binance": [cand]}, [old], now_ms=NOW, gap_min=0)
    assert got.spells[0].entered_ms is None


# ---------------------------------------------------------------- 评分输入不全：分数只会偏低


@pytest.mark.parametrize(
    ("old_stage", "shown"),
    [("STEALTH", "WATCH"), ("IGNITE", "WATCH"), ("STEALTH", "WASHOUT"), ("WASHOUT", "WATCH")],
)
def test_lower_stage_from_incomplete_inputs_is_not_believed(
    rules: SqueezeRules, old_stage: StageCode, shown: StageCode
) -> None:
    """有一项没取到就按 0 分算：掉档可能是假的。当作这一轮没见到它，下一轮再说。"""
    cand = _cand(rules, "AAA", shown)
    old = _spell(cand, old_stage, entered_ms=NOW - 999_999, seen_min_ago=10)
    got = track_stages(
        {"binance": [cand]}, [old], now_ms=NOW, gap_min=GAP, understated={cand_key(cand)}
    )
    assert (got.entries, got.spells, got.held) == ({}, (), (cand_key(cand),))
    assert got.stamp([cand])[0].stage_entered_ms is None  # 显示的阶段不可信，时刻也就不明

    whole = _cand(rules, "AAA", old_stage)  # 下一轮数据齐了：一直都在，不是「又进入了一次」
    later = track_stages({"binance": [whole]}, [old], now_ms=NOW + 10 * MIN_MS, gap_min=GAP)
    assert (later.entries, later.held) == ({}, ())
    assert later.spells[0].entered_ms == NOW - 999_999


@pytest.mark.parametrize(
    ("old_stage", "shown", "entered"),
    [
        ("STEALTH", "STEALTH", False),  # 少算了分还在原来的阶段：确实还在
        ("WATCH", "STEALTH", True),  # 少算了分都够格：确实进入了
        ("STEALTH", "IGNITE", True),
        ("PUMPING", "WATCH", True),  # 主升只看涨幅，与少算的分无关：确实离开了
    ],
)
def test_incomplete_inputs_do_not_hide_what_is_certain(
    rules: SqueezeRules, old_stage: StageCode, shown: StageCode, entered: bool
) -> None:
    cand = _cand(rules, "AAA", shown)
    old = _spell(cand, old_stage, entered_ms=NOW - 999_999, seen_min_ago=10)
    got = track_stages(
        {"binance": [cand]}, [old], now_ms=NOW, gap_min=GAP, understated={cand_key(cand)}
    )
    assert got.held == ()
    assert got.entries == ({cand_key(cand): old_stage} if entered else {})
    assert got.spells[0].last_seen_ms == NOW


def test_incomplete_inputs_are_not_held_forever(rules: SqueezeRules) -> None:
    """某一项永远取不到的合约：最多压到容忍时长，之后照所见记录，不会一直卡在旧阶段。"""
    steady, cand = _cand(rules, "OLD", "WATCH"), _cand(rules, "AAA", "WATCH")
    known = [
        _spell(steady, "WATCH", entered_ms=NOW - 5, seen_min_ago=10),
        _spell(cand, "STEALTH", entered_ms=NOW - 77, seen_min_ago=31),
    ]
    got = track_stages(
        {"binance": [steady, cand]}, known, now_ms=NOW, gap_min=GAP, understated={cand_key(cand)}
    )
    assert got.held == ()
    assert {s.inst_id: s.stage_code for s in got.spells}["AAAUSDT"] == "WATCH"


def test_which_candidates_may_be_understated(rules: SqueezeRules) -> None:
    inputs = [f.name for f in dataclasses.fields(ScoreInput) if f.name != "has_spot"]
    whole = _cand(rules, "AAA", "WATCH").model_copy(update=dict.fromkeys(inputs, 1.0))
    gaps = [
        whole.model_copy(update={"inst_id": f"NO_{name}", name: None})
        for name in inputs
        if name in type(whole).model_fields
    ]
    assert len(gaps) == len(inputs)  # 每一项评分输入都在候选里，一项都没漏看
    got = understated([whole, *gaps], spot_known=True)
    assert got == {("binance", f"NO_{name}") for name in inputs}
    # 现货清单没取到：一律当作有现货，「无现货」那一项全都没算上。
    assert understated([whole], spot_known=False) == {cand_key(whole)}


@pytest.fixture
def repo(tmp_path: Path) -> Iterator[SqueezeRepo]:
    repo = SqueezeRepo(create_db_engine(f"sqlite:///{tmp_path / 's.db'}"))
    yield repo
    repo.close()


def _events(caplog: pytest.LogCaptureFixture, name: str) -> list[dict[str, Any]]:
    return [vars(r)["ctx"] for r in caplog.records if r.getMessage() == name]


def test_starting_over_is_logged_with_the_reason(
    repo: SqueezeRepo, rules: SqueezeRules, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    cand = _cand(rules, "AAA", "STEALTH")
    first = follow_stages(repo, {"binance": [cand]}, rules.signals, now_ms=NOW)
    (event,) = _events(caplog, "stage_baseline_only")
    assert (event["exchange"], event["reason"], event["active"]) == ("binance", "no_history", 1)
    assert event["signals_held"] is True
    assert repo.stage_spells() == ()  # 只算不写：写入要等信号落库之后

    repo.save_stage_spells(first.spells)
    caplog.clear()
    follow_stages(repo, {"binance": [cand]}, rules.signals, now_ms=NOW + 45 * MIN_MS)
    (event,) = _events(caplog, "stage_baseline_only")
    assert (event["reason"], event["gap_min"], event["silent_min"]) == ("interrupted", 30, 45)


def test_unbelieved_drops_are_logged(
    repo: SqueezeRepo, rules: SqueezeRules, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    cand = _cand(rules, "AAA", "WATCH")
    repo.save_stage_spells([_spell(cand, "STEALTH", entered_ms=1, seen_min_ago=10)])
    follow_stages(
        repo, {"binance": [cand]}, rules.signals, now_ms=NOW, understated={cand_key(cand)}
    )
    (event,) = _events(caplog, "stage_drop_unconfirmed")
    assert (event["count"], event["contracts"]) == (1, ["binance:AAAUSDT"])
