"""共享夹具：内容真实性、内部一致性、content_hash 正确、与生成脚本一致。"""

import json
import runpy
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

from contract import (
    BLOCK_SPECS,
    BlockEnvelope,
    CoreBlock,
    SqueezeBlock,
    SqueezeCandidate,
    SqueezeRules,
    content_hash,
    parse_core_envelope,
    parse_squeeze_envelope,
)
from contract.rules import ScoreTier
from contract.samples import build_core_envelope, build_squeeze_envelope, main, write_fixtures

STAGES = {"PUMPING", "IGNITE", "STEALTH", "WASHOUT", "WATCH"}
WINDOWS_H = {"4h": 4, "24h": 24, "48h": 48, "72h": 72}


@pytest.fixture(scope="module")
def squeeze(fixtures_dir: Path) -> BlockEnvelope[SqueezeBlock]:
    return parse_squeeze_envelope((fixtures_dir / "squeeze.envelope.json").read_bytes())


@pytest.fixture(scope="module")
def core(fixtures_dir: Path) -> BlockEnvelope[CoreBlock]:
    return parse_core_envelope((fixtures_dir / "core.envelope.json").read_bytes())


def test_fixture_hashes_recompute_from_raw_json(fixtures_dir: Path) -> None:
    for name in ("squeeze", "core"):
        raw: dict[str, Any] = json.loads(
            (fixtures_dir / f"{name}.envelope.json").read_text(encoding="utf-8")
        )
        assert raw["content_hash"] == content_hash(raw["payload"])
        assert raw["block"] == name


def test_fixtures_match_generator_output(
    squeeze: BlockEnvelope[SqueezeBlock], core: BlockEnvelope[CoreBlock]
) -> None:
    assert squeeze == build_squeeze_envelope(), "夹具过期，请运行 uv run python -m contract.samples"
    assert core == build_core_envelope(), "夹具过期，请运行 uv run python -m contract.samples"


def test_generator_is_deterministic() -> None:
    assert build_squeeze_envelope() == build_squeeze_envelope()
    assert build_core_envelope().content_hash == build_core_envelope().content_hash


def test_write_fixtures_and_main(tmp_path: Path, fixtures_dir: Path) -> None:
    written = write_fixtures(tmp_path / "a")
    assert {p.name for p in written} == {
        *(f"{block}.envelope.json" for block in BLOCK_SPECS),
        "price.tick.json",
    }
    assert {p.parent.name for p in written} == {"a", "p4", "p6"}
    for path in written:
        relative = path.relative_to(tmp_path / "a")
        assert path.read_bytes() == (fixtures_dir / relative).read_bytes()
    assert main(["--out", str(tmp_path / "b")]) == 0
    blocker = tmp_path / "file"
    blocker.write_text("x", encoding="utf-8")
    assert main(["--out", str(blocker)]) == 1


def test_module_entrypoint(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.argv", ["contract.samples", "--out", str(tmp_path)])
    with pytest.raises(SystemExit) as excinfo:
        runpy.run_module("contract.samples", run_name="__main__")
    assert excinfo.value.code == 0
    assert (tmp_path / "squeeze.envelope.json").is_file()


def test_stage_stats_match_listed_signals(squeeze: BlockEnvelope[SqueezeBlock]) -> None:
    block = squeeze.payload
    for stat in block.stage_stats:
        mine = [s for s in block.signals if s.stage_code == stat.stage_code]
        done = [s.outcomes.h24 for s in mine if s.outcomes.h24 is not None]
        assert (stat.count, stat.sample_24h) == (len(mine), len(done))
        if done:
            wins = sum(1 for o in done if o.ret_pct > 0)
            assert stat.win_rate_24h_pct == pytest.approx(wins / len(done) * 100, abs=0.05)
            assert stat.avg_ret_24h_pct == pytest.approx(
                sum(o.ret_pct for o in done) / len(done), abs=0.005
            )


def test_coverage_requirements(squeeze: BlockEnvelope[SqueezeBlock]) -> None:
    block = squeeze.payload
    assert len(block.candidates) >= 12
    assert {c.stage_code for c in block.candidates} == STAGES
    assert {c.exchange for c in block.candidates} == {"binance", "okx"}
    assert len(block.dual) >= 3
    assert {d.cross_prio for d in block.dual} == {1, 2, 3, 4}
    assert {s.stage_code for s in block.stage_stats} == STAGES
    filled = [s for s in block.signals if s.outcomes.h72 is not None]
    pending = [s for s in block.signals if s.outcomes.h4 is None]
    partial = [s for s in block.signals if s.outcomes.h4 is not None and s.outcomes.h72 is None]
    assert filled
    assert pending
    assert partial
    assert any(c.top_ls is None and c.basis_pct is None for c in block.candidates)


def test_candidates_are_listable_and_unique(squeeze: BlockEnvelope[SqueezeBlock]) -> None:
    block = squeeze.payload
    keys = [(c.exchange, c.inst_id) for c in block.candidates]
    assert len(keys) == len(set(keys))
    for c in block.candidates:
        assert c.stage_code != "WATCH" or c.squeeze_score >= block.rules.list_min_score
        assert c.rule_version == block.rules.rule_version == block.run.rule_version
        assert c.updated_ms == block.run.finished_ms
        assert c.trade_url.startswith("https://")
        assert c.triggers


def _first_tier(tiers: tuple[ScoreTier, ...], value: float | None, op: str) -> int:
    if value is None:
        return 0
    for tier in tiers:
        hit = {
            "lt": value < tier.threshold,
            "gte": value >= tier.threshold,
            "lte": value <= tier.threshold,
        }[op]
        if hit:
            return tier.score
    return 0


def _expected_factors(c: SqueezeCandidate, rules: SqueezeRules) -> dict[str, int]:
    f = rules.factors
    f1 = (0 if c.has_spot else f.f1.no_spot_score) + sum(
        t.score for t in f.f1.interval_scores if t.interval_h == c.fr_int_h
    )
    f2 = 0
    if c.oi_m is not None and c.oi_m <= f.f2.max_oi_m:
        f2 = _first_tier(f.f2.ratio_lt, c.oi_vol_ratio, "lt")
    dois = [v for v in (c.doi_24h_pct, c.doi_48h_pct) if v is not None]
    f3 = _first_tier(f.f3.doi_gte, max(dois) if dois else None, "gte")
    f4 = _first_tier(f.f4.funding_lte, c.funding_pct, "lte")
    if c.basis_pct is not None and c.basis_pct <= f.f4.basis_lte_pct:
        f4 += f.f4.basis_bonus
    f5 = _first_tier(f.f5.ls_div_gte, c.ls_div, "gte")
    if c.ls_div is not None and c.glb_ls is not None and c.glb_ls < f.f5.glb_ls_lt:
        f5 += f.f5.glb_ls_bonus
    f6 = _first_tier(f.f6.max_3d_gte, c.max_3d_30d_pct, "gte")
    if c.dd_7d_pct is not None and f.f6.dd_7d_min_pct <= c.dd_7d_pct <= f.f6.dd_7d_max_pct:
        f6 += f.f6.dd_bonus
    return {"f1": f1, "f2": f2, "f3": f3, "f4": f4, "f5": f5, "f6": f6}


def _expected_stage(c: SqueezeCandidate, rules: SqueezeRules) -> str:
    t, chg, score = rules.stage_thresholds, c.chg_24h_pct, c.squeeze_score
    if chg >= t.pumping_chg_24h_gte:
        return "PUMPING"
    if t.ignite_chg_24h_gte <= chg < t.ignite_chg_24h_lt and score >= t.ignite_score_gte:
        return "IGNITE"
    if score >= t.stealth_score_gte and t.stealth_chg_24h_gte <= chg < t.stealth_chg_24h_lt:
        return "STEALTH"
    if (
        c.max_3d_30d_pct is not None
        and c.dd_7d_pct is not None
        and c.max_3d_30d_pct >= t.washout_max_3d_30d_gte
        and c.dd_7d_pct <= t.washout_dd_7d_lte
        and chg < t.washout_chg_24h_lt
    ):
        return "WASHOUT"
    return "WATCH"


def test_scores_and_stages_follow_rules(squeeze: BlockEnvelope[SqueezeBlock]) -> None:
    rules = squeeze.payload.rules
    labels = {s.code: s for s in rules.stages}
    for c in squeeze.payload.candidates:
        key = f"{c.exchange}:{c.sym}"
        assert c.factor_scores.model_dump() == _expected_factors(c, rules), key
        total = sum(c.factor_scores.model_dump().values())
        assert c.squeeze_score == min(rules.score_cap, total), key
        assert c.stage_code == _expected_stage(c, rules), key
        assert c.stage_label == labels[c.stage_code].label, key
        assert c.action_hint.startswith(labels[c.stage_code].action_hint), key


def test_derived_ratios_are_consistent(squeeze: BlockEnvelope[SqueezeBlock]) -> None:
    for c in squeeze.payload.candidates:
        if c.oi_m is not None:
            assert c.oi_vol_ratio == pytest.approx(c.oi_m / c.vol_24h_m, abs=1e-4)
        else:
            assert c.oi_vol_ratio is None
        if c.top_ls is not None and c.glb_ls is not None:
            assert c.ls_div == pytest.approx(c.top_ls / c.glb_ls, abs=1e-3)
        else:
            assert c.ls_div is None


def _expected_prio(a: SqueezeCandidate, b: SqueezeCandidate, rules: SqueezeRules) -> int:
    d = rules.dual
    if a.stage_code in d.strong_stages and b.stage_code in d.strong_stages:
        return 4
    fa, fb = a.funding_pct, b.funding_pct
    if fa is not None and fb is not None:
        if fa <= d.neg_funding_lte_pct and fb <= d.neg_funding_lte_pct:
            return 3
        if abs(fa - fb) >= d.funding_diff_gte_pct:
            return 2
    return 1


def test_dual_rows_are_consistent_with_candidates(squeeze: BlockEnvelope[SqueezeBlock]) -> None:
    block = squeeze.payload
    by_key = {(c.exchange, c.sym): c for c in block.candidates}
    tags = {t.prio: t.tag for t in block.rules.dual.tags}
    per_sym = Counter(c.sym for c in block.candidates)
    unpaired = {row.sym for row in block.unpaired}
    assert {d.sym for d in block.dual} == {s for s, n in per_sym.items() if n == 2} - unpaired
    for d in block.dual:
        bn, ok = by_key[("binance", d.sym)], by_key[("okx", d.sym)]
        assert d.cross_prio == _expected_prio(bn, ok, block.rules)
        assert d.cross_tag == tags[d.cross_prio]
        assert (d.binance.squeeze_score, d.binance.stage_code) == (bn.squeeze_score, bn.stage_code)
        assert (d.okx.inst_id, d.okx.price) == (ok.inst_id, ok.price)
        assert bn.funding_pct is not None
        assert ok.funding_pct is not None
        assert d.funding_diff_pct == pytest.approx(bn.funding_pct - ok.funding_pct, abs=1e-6)
        for me, peer in ((bn, ok), (ok, bn)):
            assert me.is_dual
            assert (me.cross_tag, me.cross_prio) == (d.cross_tag, d.cross_prio)
            assert (me.peer_score, me.peer_stage) == (peer.squeeze_score, peer.stage_code)
    for c in block.candidates:
        if per_sym[c.sym] == 1 or c.sym in unpaired:
            assert not c.is_dual
            assert (c.cross_tag, c.cross_prio, c.peer_score, c.peer_stage) == (None,) * 4


def test_signals_follow_backfill_rules(squeeze: BlockEnvelope[SqueezeBlock]) -> None:
    block = squeeze.payload
    rules = block.rules.signals
    settle_ms = rules.settle_delay_min * 60_000
    assert len(block.signals) <= rules.max_rows
    assert len({s.id for s in block.signals}) == len(block.signals)
    triggered = [s.triggered_ms for s in block.signals]
    assert triggered == sorted(triggered, reverse=True)
    for s in block.signals:
        assert s.stage_code != "WATCH"
        assert s.triggered_ms <= squeeze.generated_ms
        for key, outcome in s.outcomes.model_dump(mode="json").items():
            due_ms = s.triggered_ms + WINDOWS_H[key] * 3_600_000 + settle_ms
            if WINDOWS_H[key] in s.given_up_h:
                assert outcome is None, (s.id, key)
                assert due_ms < squeeze.generated_ms, "只有过了期限才谈得上放弃"
                continue
            if outcome is None:
                assert squeeze.generated_ms < due_ms, (s.id, key)
                continue
            assert due_ms <= outcome["filled_ms"] <= squeeze.generated_ms, (s.id, key)
            assert outcome["mfe_pct"] >= outcome["ret_pct"] >= outcome["mae_pct"], (s.id, key)
            assert outcome["mae_pct"] > -100


def test_stage_stats_are_plausible(squeeze: BlockEnvelope[SqueezeBlock]) -> None:
    for stat in squeeze.payload.stage_stats:
        assert stat.sample_24h <= stat.count
        metrics = (
            stat.win_rate_24h_pct,
            stat.avg_ret_24h_pct,
            stat.avg_mfe_24h_pct,
            stat.avg_mae_24h_pct,
        )
        if stat.sample_24h == 0:
            assert metrics == (None, None, None, None)
        else:
            assert all(m is not None for m in metrics)


def test_run_metadata(squeeze: BlockEnvelope[SqueezeBlock]) -> None:
    run = squeeze.payload.run
    assert run.finished_ms - run.started_ms == run.duration_ms > 0
    assert run.finished_ms <= squeeze.generated_ms
    assert run.deep_scanned.binance <= run.universe.binance
    assert run.deep_scanned.okx <= run.universe.okx
    assert run.deep_scanned.binance <= squeeze.payload.rules.prefilter.deep_scan_limit
    assert squeeze.cadence_s == 600


def test_core_fixture_content(core: BlockEnvelope[CoreBlock]) -> None:
    sources = {h.source: h for h in core.payload.data_health}
    assert {"binance.rest", "okx.rest"} <= set(sources)
    assert any(not h.ok and h.error for h in sources.values())
    assert all(h.error is None for h in sources.values() if h.ok)
    assert core.payload.notices
    assert core.schema_version == "core-1.0"
