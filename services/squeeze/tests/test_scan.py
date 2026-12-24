"""一轮扫描端到端：FakeCollector → DB → 两个能通过契约校验的信封。"""

import dataclasses
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from common.clock import FixedClock
from contract import (
    SqueezeRules,
    dump_envelope,
    parse_core_envelope,
    parse_squeeze_envelope,
    verify_content_hash,
)
from squeeze.attribution import BackfillConfig
from squeeze.inputs import decode_inputs
from squeeze.publisher import build_envelopes
from squeeze.scan import SourcesDownError, run_scan
from squeeze.storage import SqueezeRepo, create_db_engine
from squeeze.testing import FakeCollector, make_klines, make_scenario, mark_observed

M15 = 900_000
HOUR_MS = 3_600_000
NOW = 1_800_000_000_000 - 1_800_000_000_000 % M15
ROUND_MS = 600_000
CFG = BackfillConfig(give_up_h=48.0, max_signals=100)


@pytest.fixture
def repo(tmp_path: Path) -> Iterator[SqueezeRepo]:
    repo = SqueezeRepo(create_db_engine(f"sqlite:///{tmp_path / 'scan.db'}"))
    yield repo
    repo.close()


async def test_full_round_produces_valid_envelopes(repo: SqueezeRepo, rules: SqueezeRules) -> None:
    binance, okx = make_scenario(NOW)
    mark_observed(repo, NOW - ROUND_MS)
    result = await run_scan([binance, okx], repo, rules, FixedClock(NOW), CFG)
    block = result.squeeze

    assert [(c.exchange, c.sym, c.squeeze_score, c.stage_code) for c in block.candidates] == [
        ("binance", "HOT", 100, "STEALTH"),
        ("okx", "HOT", 100, "STEALTH"),
        ("binance", "PUMP", 0, "PUMPING"),
    ]
    assert all(c.updated_ms == NOW and c.rule_version == "v0.3" for c in block.candidates)
    assert [c.has_spot for c in block.candidates] == [False, False, True]
    assert [(d.sym, d.cross_prio) for d in block.dual] == [("HOT", 4)]
    assert block.dual[0].funding_diff_pct == pytest.approx(-0.03)
    assert block.rules == rules

    run = block.run
    assert (run.id, run.rule_version, run.started_ms, run.finished_ms) == ("1", "v0.3", NOW, NOW)
    assert (run.universe.binance, run.universe.okx) == (5, 1)
    assert (run.deep_scanned.binance, run.deep_scanned.okx) == (3, 1)
    assert len(run.errors) == 1
    assert "LOSTUSDT" in run.errors[0]
    assert ("fetch_deep", ("HOTUSDT", "PUMPUSDT", "LOSTUSDT", "MIDUSDT")) in binance.calls

    assert sorted((s.exchange, s.sym, s.stage_code) for s in block.signals) == [
        ("binance", "HOT", "STEALTH"),
        ("binance", "PUMP", "PUMPING"),
        ("okx", "HOT", "STEALTH"),
    ]
    assert all(s.outcomes.h4 is None and s.triggered_ms == NOW for s in block.signals)
    counts = {s.stage_code: s.count for s in block.stage_stats}
    assert counts == {"PUMPING": 1, "IGNITE": 0, "STEALTH": 2, "WASHOUT": 0, "WATCH": 0}
    assert [(p.period_d, p.stage_code, p.n) for p in block.stage_perf] == [
        (7, "PUMPING", 1),
        (7, "STEALTH", 2),
        (90, "PUMPING", 1),
        (90, "STEALTH", 2),
    ]
    assert all(sum(h.score for h in c.trigger_hits) >= c.squeeze_score for c in block.candidates)
    assert result.scored == ("binance", "okx")
    assert repo.load_candidates() == block.candidates

    assert [(h.source, h.ok) for h in result.core.data_health] == [
        ("binance.rest", True),
        ("okx.rest", True),
    ]

    squeeze_env, core_env = build_envelopes(result, generated_ms=NOW + 1, cadence_s=600)
    assert verify_content_hash(squeeze_env)
    assert verify_content_hash(core_env)
    assert parse_squeeze_envelope(dump_envelope(squeeze_env)) == squeeze_env
    assert parse_core_envelope(dump_envelope(core_env)) == core_env
    assert (squeeze_env.cadence_s, squeeze_env.generated_ms) == (600, NOW + 1)


async def test_price_mismatch_is_published_not_paired(
    repo: SqueezeRepo, rules: SqueezeRules
) -> None:
    """从采集到信封走一遍：价格对不上的不带双所标签，点名发出去，重新读回也一样。"""
    binance, okx = make_scenario(NOW)
    okx.universe = tuple(dataclasses.replace(m, price=1.31) for m in okx.universe)
    block = (await run_scan([binance, okx], repo, rules, FixedClock(NOW), CFG)).squeeze
    assert block.dual == ()
    assert [(u.sym, u.binance.price, u.okx.price, u.price_diff_pct) for u in block.unpaired] == [
        ("HOT", 1.0, 1.31, 31.0)
    ]
    assert not any(c.is_dual or c.cross_tag for c in block.candidates)


async def test_unknown_spot_list_marks_the_first_factor_missing(
    repo: SqueezeRepo, rules: SqueezeRules
) -> None:
    """现货清单没取到时按有现货算、少给分：页面要写明，留存的输入重算时也要知道。"""
    binance, okx = make_scenario(NOW)
    binance.fail = frozenset({"fetch_spot_bases"})
    block = (
        await run_scan([binance, okx], repo, rules, FixedClock(NOW), CFG, inputs_interval_s=3600)
    ).squeeze
    hot = {c.exchange: c.missing_factors for c in block.candidates if c.sym == "HOT"}
    assert hot == {"binance": ("f1",), "okx": ()}
    kept = {s.exchange: decode_inputs(s) for s in repo.archive.inputs_since(0)}
    assert {e: {r.facts.spot_known for r in rows} for e, rows in kept.items()} == {
        "binance": {False},
        "okx": {True},
    }


async def test_prices_are_kept_when_the_deep_scan_fails(
    repo: SqueezeRepo, rules: SqueezeRules
) -> None:
    """深扫断了，全市场价格还是真的：别的信号正好在这一刻到期时要用它。"""
    binance, okx = make_scenario(NOW)
    binance.fail = frozenset({"fetch_deep"})
    await run_scan([binance, okx], repo, rules, FixedClock(NOW), CFG, inputs_interval_s=3600)
    kept = repo.archive.prices_near("binance", NOW, 0)
    assert kept is not None
    assert (kept.prices["DULLUSDT"], kept.scanned) == (1.0, ())
    assert [s.exchange for s in repo.archive.inputs_since(0)] == ["okx"]


async def test_backfill_across_rounds(repo: SqueezeRepo, rules: SqueezeRules) -> None:
    mark_observed(repo, NOW - ROUND_MS)
    await run_scan(list(make_scenario(NOW)), repo, rules, FixedClock(NOW), CFG)

    second = await run_scan(
        list(make_scenario(NOW + HOUR_MS)), repo, rules, FixedClock(NOW + HOUR_MS), CFG
    )
    assert len(second.squeeze.signals) == 3  # 还在同一阶段（且冷却期内）不重复写
    assert second.squeeze.run.id == "2"

    later = NOW + 4 * HOUR_MS + M15
    binance, okx = make_scenario(later)
    closes = [1.0 + 0.01 * (i + 1) for i in range(16)]
    binance = dataclasses.replace(binance, klines={"HOTUSDT": make_klines(NOW, closes)})
    third = await run_scan([binance, okx], repo, rules, FixedClock(later), CFG)

    by_key = {(s.exchange, s.sym): s for s in third.squeeze.signals}
    filled = by_key["binance", "HOT"].outcomes.h4
    assert filled is not None
    assert (filled.ret_pct, filled.mfe_pct, filled.mae_pct, filled.filled_ms) == (
        16.0,
        16.0,
        1.0,
        later,
    )
    assert by_key["binance", "HOT"].outcomes.h24 is None
    assert by_key["okx", "HOT"].outcomes.h4 is None  # 该所没给 K 线：保持待回填
    assert by_key["binance", "PUMP"].outcomes.h4 is None
    assert len(third.squeeze.run.errors) == 1  # 只有 LOST；K 线缺口不算错误
    assert parse_squeeze_envelope(
        dump_envelope(build_envelopes(third, generated_ms=later, cadence_s=600)[0])
    )


async def test_exchange_failure_does_not_break_the_round(
    repo: SqueezeRepo, rules: SqueezeRules
) -> None:
    binance, okx = make_scenario(NOW)
    # 替身自报的健康保持 ok=True：必须由扫描结果把它改判为不可用
    # （真实采集器的用例见 test_scan_resilience）。
    broken = dataclasses.replace(binance, fail=frozenset({"fetch_universe"}))
    result = await run_scan([broken, okx], repo, rules, FixedClock(NOW), CFG)
    assert [(c.exchange, c.sym) for c in result.squeeze.candidates] == [("okx", "HOT")]
    assert result.squeeze.dual == ()
    assert (result.squeeze.run.universe.binance, result.squeeze.run.deep_scanned.binance) == (0, 0)
    assert any(e.startswith("binance") for e in result.squeeze.run.errors)
    health = {h.source: h for h in result.core.data_health}
    assert health["binance.rest"].ok is False
    assert "全市场行情获取失败" in (health["binance.rest"].error or "")
    assert health["okx.rest"].ok is True
    assert verify_content_hash(build_envelopes(result, generated_ms=NOW, cadence_s=600)[0])


@pytest.mark.parametrize("method", ["fetch_spot_bases", "fetch_deep"])
async def test_partial_failures_are_recorded(
    repo: SqueezeRepo, rules: SqueezeRules, method: str
) -> None:
    binance, okx = make_scenario(NOW)
    broken = dataclasses.replace(okx, fail=frozenset({method}))
    result = await run_scan([binance, broken], repo, rules, FixedClock(NOW), CFG)
    okx_rows = [c for c in result.squeeze.candidates if c.exchange == "okx"]
    assert any(e.startswith("okx") for e in result.squeeze.run.errors)
    if method == "fetch_spot_bases":
        # 现货清单拿不到时按「有现货」处理，不白送无现货加分
        assert [(c.has_spot, c.factor_scores.f1) for c in okx_rows] == [(True, 12)]
    else:
        assert okx_rows == []


async def test_health_failure_and_unknown_exchange(repo: SqueezeRepo, rules: SqueezeRules) -> None:
    class NoHealth(FakeCollector):
        def health(self):  # type: ignore[no-untyped-def]
            raise RuntimeError("boom")

    with pytest.raises(SourcesDownError) as down:
        await run_scan([NoHealth(name="okx")], repo, rules, FixedClock(NOW), CFG)
    (health,) = down.value.core.data_health
    assert (health.source, health.ok) == ("okx", False)

    with pytest.raises(ValueError, match="未知的交易所"):
        await run_scan([FakeCollector(name="bybit")], repo, rules, FixedClock(NOW), CFG)
    with pytest.raises(ValueError, match="重复"):
        await run_scan(
            [FakeCollector(name="okx"), FakeCollector(name="okx")],
            repo,
            rules,
            FixedClock(NOW),
            CFG,
        )


async def test_signals_in_block_are_limited_and_newest_first(
    repo: SqueezeRepo, rules: SqueezeRules
) -> None:
    extra = {"max_rows": 2, "cooldown_h": 0.5, "repeat_in_stage": True}
    small = rules.model_copy(update={"signals": rules.signals.model_copy(update=extra)})
    await run_scan(list(make_scenario(NOW)), repo, small, FixedClock(NOW), CFG)
    later = NOW + HOUR_MS
    result = await run_scan(list(make_scenario(later)), repo, small, FixedClock(later), CFG)
    assert len(result.squeeze.signals) == 2
    assert all(s.triggered_ms == later for s in result.squeeze.signals)
    assert sum(s.count for s in result.squeeze.stage_stats) == 6


async def test_dirty_deep_row_only_drops_that_instrument(
    repo: SqueezeRepo, rules: SqueezeRules
) -> None:
    binance, okx = make_scenario(NOW)
    # 采集器回了一行交易所对不上的深扫数据：只丢这一个合约并记错误
    bad = dataclasses.replace(binance.deep[1], exchange="okx")
    dirty = dataclasses.replace(binance, deep=(binance.deep[0], bad, binance.deep[2]))
    result = await run_scan([dirty, okx], repo, rules, FixedClock(NOW), CFG)
    assert [c.sym for c in result.squeeze.candidates] == ["HOT", "HOT"]
    (error,) = result.squeeze.run.errors
    assert "PUMPUSDT" in error
    assert "LOSTUSDT" in error


def _fields(collector: FakeCollector) -> dict[str, Any]:
    return {f.name: getattr(collector, f.name) for f in dataclasses.fields(collector)}


class _NoisyCollector(FakeCollector):
    """带协议之外的 `pop_errors()` 的采集器替身（真实采集器都有它）。"""

    def pop_errors(self) -> tuple[str, ...]:
        return tuple(f"binance:SYM{i}USDT:oi_hist:超时" for i in range(25))


class _BrokenPopCollector(FakeCollector):
    def pop_errors(self) -> tuple[str, ...]:
        raise RuntimeError("boom")


async def test_collector_error_summaries_enter_run_errors(
    repo: SqueezeRepo, rules: SqueezeRules
) -> None:
    binance, okx = make_scenario(NOW)
    noisy = _NoisyCollector(**_fields(binance))
    result = await run_scan([noisy, okx], repo, rules, FixedClock(NOW), CFG)
    errors = result.squeeze.run.errors
    assert "binance:SYM0USDT:oi_hist:超时" in errors
    assert "binance:SYM19USDT:oi_hist:超时" in errors
    assert "binance:SYM20USDT:oi_hist:超时" not in errors
    assert any("另有 5 条" in e for e in errors)


async def test_pop_errors_failure_does_not_break_the_round(
    repo: SqueezeRepo, rules: SqueezeRules
) -> None:
    binance, okx = make_scenario(NOW)
    broken = _BrokenPopCollector(**_fields(binance))
    result = await run_scan([broken, okx], repo, rules, FixedClock(NOW), CFG)
    assert result.squeeze.run.universe.binance == 5
