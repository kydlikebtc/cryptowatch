"""信号：进入非 WATCH 阶段时写入、冷却期去重、快照冻结。"""

import json
import logging
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

import pytest

from contract import SqueezeCandidate, SqueezeRules, StageCode
from squeeze.candidate import build_candidate
from squeeze.domain import DeepRow
from squeeze.signals import plan_signals, record_signals, to_signal_row
from squeeze.storage import (
    ContractKey,
    OutcomeValues,
    RunRecord,
    SqueezeRepo,
    create_db_engine,
)
from squeeze.testing import make_market

NOW = 1_800_000_000_000
HOUR_MS = 3_600_000


def _cand(rules: SqueezeRules, sym: str, stage: StageCode, price: float = 2.0) -> SqueezeCandidate:
    market = make_market(sym=sym, price=price)
    deep = DeepRow(exchange="binance", inst_id=market.inst_id)
    base = build_candidate(market, deep, True, rules, updated_ms=NOW)
    return base.model_copy(update={"stage_code": stage, "squeeze_score": 61})


@pytest.fixture
def repo(tmp_path: Path) -> Iterator[SqueezeRepo]:
    repo = SqueezeRepo(create_db_engine(f"sqlite:///{tmp_path / 's.db'}"))
    yield repo
    repo.close()


def _run(repo: SqueezeRepo) -> int:
    return repo.save_run(
        RunRecord(
            started_ms=NOW,
            finished_ms=NOW,
            rule_version="v0.1",
            universe_binance=0,
            universe_okx=0,
            deep_binance=0,
            deep_okx=0,
            errors=(),
        )
    )


def _entered(
    cands: Sequence[SqueezeCandidate], prev: StageCode | None = "WATCH"
) -> dict[ContractKey, StageCode | None]:
    """把这些候选都当成本轮刚从 `prev` 进入的。"""
    return {(c.exchange, c.inst_id): prev for c in cands}


def test_watch_candidates_never_signal(rules: SqueezeRules) -> None:
    cands = [_cand(rules, "W", "WATCH"), _cand(rules, "S", "STEALTH")]
    drafts = plan_signals(cands, {}, now_ms=NOW, cooldown_h=6.0)
    assert [(d.sym, d.stage_code, d.score, d.price, d.triggered_ms) for d in drafts] == [
        ("S", "STEALTH", 61, 2.0, NOW)
    ]
    assert json.loads(drafts[0].snapshot_json)["sym"] == "S"
    assert SqueezeCandidate.model_validate_json(drafts[0].snapshot_json) == cands[1]


@pytest.mark.parametrize(
    ("age_ms", "written"),
    [(0, False), (6 * HOUR_MS - 1, False), (6 * HOUR_MS, True), (7 * HOUR_MS, True)],
)
def test_cooldown_boundary(rules: SqueezeRules, age_ms: int, written: bool) -> None:
    cand = _cand(rules, "S", "STEALTH")
    last = {("binance", cand.inst_id, "STEALTH"): NOW - age_ms}
    drafts = plan_signals([cand], last, now_ms=NOW, cooldown_h=6.0)
    assert bool(drafts) is written


def test_cooldown_is_per_exchange_instrument_and_stage(rules: SqueezeRules) -> None:
    cand = _cand(rules, "S", "IGNITE")
    last = {
        ("binance", cand.inst_id, "STEALTH"): NOW - 1,
        ("okx", cand.inst_id, "IGNITE"): NOW - 1,
        ("binance", "OTHERUSDT", "IGNITE"): NOW - 1,
    }
    assert len(plan_signals([cand], last, now_ms=NOW, cooldown_h=6.0)) == 1


def test_duplicates_within_one_round_collapse(rules: SqueezeRules) -> None:
    cand = _cand(rules, "S", "STEALTH")
    assert len(plan_signals([cand, cand], {}, now_ms=NOW, cooldown_h=6.0)) == 1


def test_staying_in_a_stage_never_signals_again(rules: SqueezeRules) -> None:
    """v0.2：停留多久都不再记；只有进入的那一刻记一条，并写明从哪个阶段来。"""
    staying, entering, fresh = (_cand(rules, s, "STEALTH") for s in ("OLD", "NEW", "1ST"))
    entries = {**_entered([entering], "WASHOUT"), **_entered([fresh], None)}
    drafts = plan_signals(
        [staying, entering, fresh],
        {},
        now_ms=NOW,
        cooldown_h=6.0,
        repeat_in_stage=False,
        entries=entries,
    )
    assert [(d.sym, d.prev_stage_code) for d in drafts] == [("NEW", "WASHOUT"), ("1ST", None)]


def test_repeat_in_stage_keeps_the_old_behaviour(rules: SqueezeRules) -> None:
    """旧规则文件：不看有没有进入，过了冷却期就再记一条；恰好进入时照样写明来源。"""
    staying, entering = _cand(rules, "OLD", "STEALTH"), _cand(rules, "NEW", "STEALTH")
    drafts = plan_signals(
        [staying, entering],
        {},
        now_ms=NOW,
        cooldown_h=6.0,
        repeat_in_stage=True,
        entries=_entered([entering]),
    )
    assert [(d.sym, d.prev_stage_code) for d in drafts] == [("OLD", None), ("NEW", "WATCH")]


def test_entering_watch_is_not_a_signal(rules: SqueezeRules) -> None:
    cand = _cand(rules, "W", "WATCH")
    entries = _entered([cand], "STEALTH")
    assert (
        plan_signals([cand], {}, now_ms=NOW, cooldown_h=6.0, repeat_in_stage=False, entries=entries)
        == ()
    )


def test_record_signals_dedupes_against_database(repo: SqueezeRepo, rules: SqueezeRules) -> None:
    """来回抖动：冷却期内再次进入同一阶段不重复记，换到别的阶段照记。"""
    cands = [_cand(rules, "S", "STEALTH"), _cand(rules, "P", "PUMPING"), _cand(rules, "W", "WATCH")]
    run_id = _run(repo)

    def record(items: Sequence[SqueezeCandidate], now_ms: int) -> tuple[int, ...]:
        return record_signals(
            repo, run_id, items, rules.signals, now_ms=now_ms, entries=_entered(items)
        )

    assert len(record(cands, NOW)) == 2
    assert record(cands, NOW + HOUR_MS) == ()
    moved = [cands[0].model_copy(update={"stage_code": "IGNITE"})]
    assert len(record(moved, NOW + HOUR_MS)) == 1
    assert len(record(cands, NOW + 6 * HOUR_MS)) == 2
    assert len(repo.recent_signals(100)) == 5


def test_recording_logs_why_nothing_or_little_was_written(
    repo: SqueezeRepo, rules: SqueezeRules, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    staying, entering, cooling = (_cand(rules, s, "STEALTH") for s in ("OLD", "NEW", "HOT"))
    watch, run_id = _cand(rules, "W", "WATCH"), _run(repo)
    record_signals(repo, run_id, [cooling], rules.signals, now_ms=NOW, entries=_entered([cooling]))
    caplog.clear()
    record_signals(
        repo,
        run_id,
        [staying, entering, cooling, watch],
        rules.signals,
        now_ms=NOW + HOUR_MS,
        entries=_entered([entering, cooling, watch]),
    )
    (ctx,) = _events(caplog, "signals_recorded")
    assert (ctx["active_candidates"], ctx["entered"], ctx["written"]) == (3, 2, 1)
    assert (ctx["staying"], ctx["suppressed_by_cooldown"]) == (1, 1)
    assert ctx["repeat_in_stage"] is False


def _events(caplog: pytest.LogCaptureFixture, name: str) -> list[dict[str, Any]]:
    return [vars(r)["ctx"] for r in caplog.records if r.getMessage() == name]


def test_snapshot_is_frozen_at_trigger_time(repo: SqueezeRepo, rules: SqueezeRules) -> None:
    cand = _cand(rules, "S", "STEALTH", price=2.0)
    (signal_id,) = record_signals(
        repo, _run(repo), [cand], rules.signals, now_ms=NOW, entries=_entered([cand])
    )
    snapshot = repo.signal_snapshot(signal_id)
    assert snapshot is not None
    assert SqueezeCandidate.model_validate_json(snapshot) == cand


def test_to_signal_row_maps_windows(repo: SqueezeRepo, rules: SqueezeRules) -> None:
    cand = _cand(rules, "S", "STEALTH")
    (signal_id,) = record_signals(
        repo, _run(repo), [cand], rules.signals, now_ms=NOW, entries=_entered([cand])
    )
    repo.save_outcome(signal_id, 4, OutcomeValues(1.0, 2.0, -1.0, NOW + 5 * HOUR_MS))
    repo.save_outcome(signal_id, 72, OutcomeValues(3.0, 4.0, -2.0, NOW + 73 * HOUR_MS))
    row = to_signal_row(repo.recent_signals(1)[0], given_up_h=(24, 48))
    assert (row.id, row.exchange, row.sym, row.stage_code) == ("1", "binance", "S", "STEALTH")
    assert (row.score, row.price, row.triggered_ms) == (61, 2.0, NOW)
    assert (row.prev_stage_code, row.given_up_h) == ("WATCH", (24, 48))
    dumped = row.model_dump(mode="json")["outcomes"]
    assert dumped["4h"] == {
        "ret_pct": 1.0,
        "mfe_pct": 2.0,
        "mae_pct": -1.0,
        "filled_ms": NOW + 5 * HOUR_MS,
        "btc_ret_pct": None,
        "peers_ret_pct": None,
    }
    assert dumped["24h"] is None
    assert dumped["48h"] is None
    assert dumped["72h"]["ret_pct"] == 3.0
