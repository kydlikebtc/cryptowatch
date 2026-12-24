"""SQLAlchemy 仓储：runs / candidates / signals / signal_outcomes。"""

import json
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import inspect

from contract import SqueezeRules
from squeeze.candidate import build_candidate
from squeeze.domain import DeepRow
from squeeze.storage import (
    OutcomeValues,
    RunRecord,
    SignalDraft,
    SqueezeRepo,
    StorageError,
    create_db_engine,
)
from squeeze.testing import make_market

NOW = 1_800_000_000_000
RUN = RunRecord(
    started_ms=NOW - 5_000,
    finished_ms=NOW,
    rule_version="v0.1",
    universe_binance=500,
    universe_okx=300,
    deep_binance=120,
    deep_okx=90,
    errors=("okx: 深扫缺 2 个标的",),
)


@pytest.fixture
def repo(tmp_path: Path) -> Iterator[SqueezeRepo]:
    repo = SqueezeRepo(create_db_engine(f"sqlite:///{tmp_path / 'nested' / 'squeeze.db'}"))
    yield repo
    repo.close()


def _draft(sym: str = "AAA", stage: str = "STEALTH", triggered_ms: int = NOW) -> SignalDraft:
    return SignalDraft(
        exchange="binance",
        sym=sym,
        inst_id=f"{sym}USDT",
        stage_code=stage,  # type: ignore[arg-type]
        score=60,
        price=1.5,
        triggered_ms=triggered_ms,
        snapshot_json=json.dumps({"sym": sym}, separators=(",", ":")),
    )


def test_engine_creates_tables_and_parent_dir(tmp_path: Path) -> None:
    engine = create_db_engine(f"sqlite:///{tmp_path / 'a' / 'b' / 'x.db'}")
    tables = set(inspect(engine).get_table_names())
    engine.dispose()
    assert tables == {
        "runs",
        "candidates",
        "signals",
        "signal_outcomes",
        "signal_give_ups",
        "stage_spells",
    }
    assert (tmp_path / "a" / "b" / "x.db").exists()


def test_in_memory_engine_works() -> None:
    repo = SqueezeRepo(create_db_engine("sqlite://"))
    assert repo.save_run(RUN) == 1
    assert repo.save_run(RUN) == 2
    repo.close()


def test_bad_url_raises_storage_error() -> None:
    with pytest.raises(StorageError):
        create_db_engine("not-a-url")


def test_run_roundtrip(repo: SqueezeRepo) -> None:
    run_id = repo.save_run(RUN)
    assert repo.load_run(run_id) == RUN
    assert repo.load_run(999) is None


def test_candidates_are_replaced_each_round(repo: SqueezeRepo, rules: SqueezeRules) -> None:
    def cand(sym: str) -> object:
        market = make_market(sym=sym)
        deep = DeepRow(exchange="binance", inst_id=market.inst_id)
        return build_candidate(market, deep, True, rules, updated_ms=NOW)

    first = (cand("AAA"), cand("BBB"))
    run_1 = repo.save_run(RUN)
    repo.replace_candidates(run_1, first)  # type: ignore[arg-type]
    assert repo.load_candidates() == first
    run_2 = repo.save_run(RUN)
    repo.replace_candidates(run_2, first[1:])  # type: ignore[arg-type]
    assert repo.load_candidates() == first[1:]
    repo.replace_candidates(run_2, ())
    assert repo.load_candidates() == ()


def test_signals_insert_and_query(repo: SqueezeRepo) -> None:
    run_id = repo.save_run(RUN)
    ids = repo.insert_signals(
        run_id,
        [
            _draft("AAA", triggered_ms=NOW - 3_000),
            _draft("BBB", triggered_ms=NOW - 2_000),
            _draft("AAA", triggered_ms=NOW - 1_000),
            _draft("AAA", stage="IGNITE", triggered_ms=NOW - 500),
        ],
    )
    assert ids == (1, 2, 3, 4)
    assert _draft("AAA").key == ("binance", "AAAUSDT", "STEALTH")
    assert repo.insert_signals(run_id, []) == ()

    recent = repo.recent_signals(3)
    assert [s.id for s in recent] == [4, 3, 2]
    assert recent[0].stage_code == "IGNITE"
    assert (recent[0].price, recent[0].score, recent[0].inst_id) == (1.5, 60, "AAAUSDT")
    assert [s.id for s in repo.signals_since(NOW - 2_000)] == [4, 3, 2]
    assert repo.signal_snapshot(1) == '{"sym":"AAA"}'
    assert repo.signal_snapshot(99) is None

    latest = repo.latest_signal_ms(NOW - 2_500)
    assert latest == {
        ("binance", "AAAUSDT", "STEALTH"): NOW - 1_000,
        ("binance", "BBBUSDT", "STEALTH"): NOW - 2_000,
        ("binance", "AAAUSDT", "IGNITE"): NOW - 500,
    }


def test_outcomes_attach_to_signals_and_are_idempotent(repo: SqueezeRepo) -> None:
    (signal_id,) = repo.insert_signals(repo.save_run(RUN), [_draft()])
    first = OutcomeValues(ret_pct=1.5, mfe_pct=4.0, mae_pct=-2.0, filled_ms=NOW)
    assert repo.save_outcome(signal_id, 4, first) is True
    again = OutcomeValues(ret_pct=9.9, mfe_pct=9.9, mae_pct=9.9, filled_ms=NOW + 1)
    assert repo.save_outcome(signal_id, 4, again) is False
    repo.save_outcome(signal_id, 24, again)

    (stored,) = repo.recent_signals(10)
    assert stored.outcome(4) == first
    assert stored.outcome(24) == again
    assert stored.outcome(48) is None
    assert [w for w, _ in stored.outcomes] == [4, 24]


def test_outcome_for_unknown_signal_raises(repo: SqueezeRepo) -> None:
    values = OutcomeValues(ret_pct=1.0, mfe_pct=1.0, mae_pct=1.0, filled_ms=NOW)
    with pytest.raises(StorageError):
        repo.save_outcome(12345, 4, values)


# ---------------------------------------------------------------- 放弃标记与保留期（R-06 / R-10）


def _run_at(ms: int) -> RunRecord:
    return RunRecord(
        started_ms=ms,
        finished_ms=ms,
        rule_version="v0.1",
        universe_binance=0,
        universe_okx=0,
        deep_binance=0,
        deep_okx=0,
        errors=(),
    )


def _draft_at(ms: int, inst_id: str = "AAAUSDT") -> SignalDraft:
    return SignalDraft(
        exchange="binance",
        sym="AAA",
        inst_id=inst_id,
        stage_code="STEALTH",
        score=60,
        price=1.0,
        triggered_ms=ms,
        snapshot_json="{}",
    )


def test_mark_given_up_is_idempotent(repo: SqueezeRepo) -> None:
    run_id = repo.save_run(_run_at(1_000))
    (signal_id,) = repo.insert_signals(run_id, [_draft_at(1_000)])
    assert repo.mark_given_up(signal_id, 4, at_ms=2_000) is True
    assert repo.mark_given_up(signal_id, 4, at_ms=3_000) is False
    assert repo.given_up_windows(0) == frozenset({(signal_id, 4)})
    assert repo.given_up_windows(1_001) == frozenset()  # 按信号触发时刻过滤


def test_prune_removes_old_rows_and_keeps_recent_ones(repo: SqueezeRepo) -> None:
    old_run = repo.save_run(_run_at(1_000))
    (old_signal,) = repo.insert_signals(old_run, [_draft_at(1_000)])
    repo.save_outcome(old_signal, 4, OutcomeValues(1.0, 2.0, -1.0, 5_000))
    repo.mark_given_up(old_signal, 24, at_ms=6_000)
    empty_old_run = repo.save_run(_run_at(2_000))
    new_run = repo.save_run(_run_at(50_000))
    (new_signal,) = repo.insert_signals(new_run, [_draft_at(50_000, "BBBUSDT")])
    repo.save_outcome(new_signal, 4, OutcomeValues(1.0, 2.0, -1.0, 60_000))

    report = repo.prune_before(10_000)

    assert (report.signals, report.outcomes, report.give_ups, report.runs) == (1, 1, 1, 2)
    assert [s.id for s in repo.signals_since(0)] == [new_signal]
    assert repo.signals_since(0)[0].outcome(4) is not None
    assert repo.load_run(old_run) is None
    assert repo.load_run(empty_old_run) is None
    assert repo.load_run(new_run) is not None
    assert repo.given_up_windows(0) == frozenset()


def test_prune_keeps_old_run_still_referenced_by_candidates(
    repo: SqueezeRepo, rules: SqueezeRules
) -> None:
    market = make_market(sym="AAA")
    deep = DeepRow(exchange="binance", inst_id=market.inst_id)
    run_id = repo.save_run(_run_at(1_000))
    repo.replace_candidates(run_id, [build_candidate(market, deep, True, rules, updated_ms=NOW)])
    report = repo.prune_before(10_000)
    assert report.runs == 0
    assert repo.load_run(run_id) is not None
