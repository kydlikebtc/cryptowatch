"""P4 的 score / sentinel_stats 两个新块：字段集合、注册、模型约束、样例自洽、夹具防漂移。"""

import json
from itertools import pairwise
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel, ValidationError

from contract import (
    BLOCK_SPECS,
    BaselineRow,
    Disclosure,
    DisclosureIc,
    DisclosureSample,
    FactorRow,
    ScoreBlock,
    ScoreConflict,
    ScorePoint,
    ScorePreview,
    ScoreRange,
    ScoreView,
    SentinelStatsBlock,
    StatsRow,
    TopFactor,
    TrainedSpan,
    WindowStats,
    build_envelope,
    content_hash,
    parse_envelope,
    sample_tag_of,
)
from contract.samples import (
    P4_BLOCKS,
    build_p4_envelopes,
    build_score_block,
    build_sentinel_stats_block,
)

GENERATED_MS = 1_797_674_400_000
STEP_MS = 4 * 3_600_000

SPEC_FIELDS: dict[type[BaseModel], list[str]] = {
    ScoreBlock: [
        "symbol", "as_of_ms", "factor_set_version", "live", "shadow", "preview", "history",
        "range_30d", "factors", "disclosure", "shadow_track", "replayed",
    ],
    ScoreView: [
        "scorer_version", "config_hash", "status", "score", "band", "band_label", "coverage",
        "core_coverage", "n_used", "n_total", "top", "conflict", "trained",
        "evidence", "factor_set_version",
    ],
    TopFactor: ["factor_id", "label", "points"],
    ScoreConflict: ["active", "reason"],
    TrainedSpan: ["from_ms", "to_ms", "run_id"],
    ScorePreview: ["as_of_ms", "score", "band", "coverage"],
    ScorePoint: ["ts_ms", "score", "band"],
    ScoreRange: ["min", "max", "p10", "p90"],
    FactorRow: [
        "id", "family", "label", "layer", "history_class", "parity", "raw", "raw_unit", "norm",
        "cat", "coverage", "reason", "as_of_ms", "weight", "sign", "points", "baseline_n",
        "seed_share", "evidence", "prior_sign",
    ],
    Disclosure: [
        "sample", "ic", "hypotheses_tested", "holdout_checked", "live_since_ms", "live_days",
        "notes",
    ],
    DisclosureSample: ["span_days", "n_bars", "n_eff"],
    DisclosureIc: ["window_h", "value", "t_adj", "n_eff"],
    SentinelStatsBlock: ["rule_version", "windows_h", "baseline", "rows"],
    BaselineRow: [
        "period", "window_h", "n", "up_share_pct", "avg_ret_pct", "avg_abs_ret_pct", "source",
    ],
    StatsRow: [
        "rule_id", "rule_version", "dir", "severity", "source", "period", "n", "by_window",
    ],
    WindowStats: [
        "window_h", "filled", "n_eff", "sample_tag", "win_rate_pct", "ci_low_pct", "ci_high_pct",
        "avg_ret_pct", "med_ret_pct", "avg_mfe_pct", "avg_mae_pct", "avg_abs_ret_pct",
        "edge_pct", "cluster_share_pct",
    ],
}  # fmt: skip
MINOR_UPGRADE_DEFAULTED: dict[type[BaseModel], set[str]] = {
    ScoreBlock: {"shadow_track", "replayed"},
    ScoreView: {"evidence", "factor_set_version"},
    FactorRow: {"evidence", "prior_sign"},
    BaselineRow: {"source"},
}
"""1.1 为兼容 1.0 payload 而带默认值的键（仅此几个；序列化时恒输出）。"""
BUILDERS = {"score": build_score_block, "sentinel_stats": build_sentinel_stats_block}
EXPECTED_SPECS = {"score": ("score-1.1", 3600), "sentinel_stats": ("sentinel_stats-1.1", 900)}


def _dump(model: BaseModel) -> dict[str, Any]:
    data: dict[str, Any] = model.model_dump(mode="json")
    return data


@pytest.mark.parametrize("model", list(SPEC_FIELDS), ids=lambda m: m.__name__)
def test_field_sets_are_locked_and_every_key_is_required(model: type[BaseModel]) -> None:
    assert list(model.model_fields) == SPEC_FIELDS[model]
    optional = {name for name, f in model.model_fields.items() if not f.is_required()}
    assert optional == MINOR_UPGRADE_DEFAULTED.get(model, set())


@pytest.mark.parametrize("block", P4_BLOCKS)
def test_registered_round_trip_and_fixture(block: str, fixtures_dir: Path) -> None:
    spec = BLOCK_SPECS[block]
    assert (spec.schema_version, spec.default_cadence_s) == EXPECTED_SPECS[block]
    payload = BUILDERS[block]()
    assert isinstance(payload, spec.payload_type)
    built = {e.block: e for e in build_p4_envelopes()}[block]
    raw = json.loads((fixtures_dir / f"{block}.envelope.json").read_text(encoding="utf-8"))
    assert parse_envelope(block, raw) == built, "夹具过期，请运行 uv run python -m contract.samples"
    assert raw["content_hash"] == content_hash(raw["payload"])
    assert build_envelope(block, payload, generated_ms=GENERATED_MS, cadence_s=60).payload == (
        built.payload
    )


# ---------------------------------------------------------------- score 样例自洽
def test_score_sample_adds_up() -> None:
    block = build_score_block()
    weighted = [row for row in block.factors if row.weight]
    used = [row for row in weighted if row.points is not None]
    assert sum(row.weight for row in weighted) == 100
    assert (block.live.n_used, block.live.n_total) == (len(used), len(weighted)) == (17, 19)
    total = sum(row.weight for row in used)
    assert block.live.coverage == total / 100 == 0.92
    points = sum(row.points for row in used if row.points is not None)
    assert block.live.score is not None
    assert abs(block.live.score - 100 * points / total) <= 0.5
    core = [row for row in weighted if row.layer == "core"]
    core_used = sum(row.weight for row in core if row.points is not None)
    assert block.live.core_coverage == core_used / sum(row.weight for row in core) == 0.95
    by_id = {row.id: row for row in block.factors}
    assert by_id["E_stable_chg_7d"].norm is not None, "许可未清的因子照常显示读数"
    assert by_id["E_stable_chg_7d"].points is None
    assert by_id["E_btc_qqq"].reason == "not_connected"
    assert {row.reason for row in block.factors} >= {None, "short_baseline", "not_connected"}


def test_score_sample_times_and_history() -> None:
    block = build_score_block()
    assert block.as_of_ms % STEP_MS == 0
    assert block.preview is not None
    assert block.preview.as_of_ms == GENERATED_MS
    times = [point.ts_ms for point in block.history]
    assert len(times) == 180
    assert {b - a for a, b in pairwise(times)} == {STEP_MS}
    assert (times[-1], block.history[-1].score) == (block.as_of_ms, block.live.score)
    assert {point.band for point in block.history} >= {"bear", "neutral", "bull"}
    assert block.range_30d is not None
    scores = [point.score for point in block.history]
    assert (block.range_30d.min, block.range_30d.max) == (min(scores), max(scores))


def test_live_prior_version_claims_no_backtest() -> None:
    disclosure = build_score_block().disclosure
    assert (disclosure.sample, disclosure.ic, disclosure.hypotheses_tested) == (None, None, None)
    assert not disclosure.holdout_checked
    assert len(disclosure.notes) == 5
    assert not any("没有经过回测" in note for note in disclosure.notes), "线上已换掉这半句"


# ---------------------------------------------------------------- score 约束
@pytest.mark.parametrize(
    ("patch", "message"),
    [
        ({"score": None}, "同时为 null"),
        ({"band": None}, "同时为 null"),
        ({"n_used": 20}, "n_used"),
        ({"status": "calibrated"}, "训练区间"),
        ({"conflict": {"active": True, "reason": None}}, "reason"),
        ({"score": 101}, "less than or equal to 100"),
        ({"score": 12.5}, "int"),
        ({"config_hash": "xyz"}, "pattern"),
        ({"coverage": 1.2}, "less than or equal to 1"),
    ],
)
def test_score_view_constraints(patch: dict[str, Any], message: str) -> None:
    view = _dump(build_score_block().live)
    with pytest.raises(ValidationError, match=message):
        ScoreView.model_validate({**view, **patch})


def test_score_view_insufficient_state_and_top_order() -> None:
    view = _dump(build_score_block().live)
    empty = {**view, "score": None, "band": None, "band_label": "数据不足", "coverage": 0.4}
    assert ScoreView.model_validate(empty).score is None
    with pytest.raises(ValidationError, match="降序"):
        ScoreView.model_validate({**view, "top": list(reversed(view["top"]))})


@pytest.mark.parametrize(
    ("factor", "patch", "message"),
    [
        ("F_zspot_24h", {"norm": None}, "reason"),
        ("F_zspot_24h", {"reason": "no_data"}, "reason"),
        ("E_btc_qqq", {"reason": None}, "reason"),
        ("E_btc_qqq", {"points": 1.0}, "points"),
        ("F_zspot_24h", {"points": 10.5}, "points"),
        ("F_zspot_24h", {"layer": "watch"}, "watch"),
        ("F_cvd_px_gap", {"layer": "core"}, "watch"),
        ("F_zspot_24h", {"norm": 1.01}, "less than or equal to 1"),
        ("F_zspot_24h", {"sign": 2}, "sign"),
    ],
)
def test_factor_row_constraints(factor: str, patch: dict[str, Any], message: str) -> None:
    row = next(_dump(r) for r in build_score_block().factors if r.id == factor)
    assert FactorRow.model_validate(row)
    with pytest.raises(ValidationError, match=message):
        FactorRow.model_validate({**row, **patch})


def test_score_block_constraints() -> None:
    block = _dump(build_score_block())
    with pytest.raises(ValidationError, match="重复"):
        ScoreBlock.model_validate({**block, "factors": [*block["factors"], block["factors"][0]]})
    with pytest.raises(ValidationError, match="不在 factors"):
        ScoreBlock.model_validate({**block, "factors": block["factors"][10:]})
    with pytest.raises(ValidationError, match="升序"):
        ScoreBlock.model_validate({**block, "history": list(reversed(block["history"]))})
    preview = {**block["preview"], "as_of_ms": block["as_of_ms"]}
    with pytest.raises(ValidationError, match="preview"):
        ScoreBlock.model_validate({**block, "preview": preview})
    with pytest.raises(ValidationError, match="同时为 null"):
        ScorePreview.model_validate({**block["preview"], "band": None})
    with pytest.raises(ValidationError, match="p10"):
        ScoreRange(min=-10, max=10, p10=-20, p90=5)
    nothing: dict[str, Any] = {
        **block,
        "shadow": None,
        "preview": None,
        "history": [],
        "range_30d": None,
        "shadow_track": None,
        "replayed": [],
    }
    assert ScoreBlock.model_validate(nothing).range_30d is None


def test_disclosure_needs_notes_and_holdout() -> None:
    disclosure = _dump(build_score_block().disclosure)
    with pytest.raises(ValidationError, match="notes"):
        Disclosure.model_validate({**disclosure, "notes": []})
    ic = {"window_h": 24, "value": 0.05, "t_adj": 2.4, "n_eff": 180}
    with pytest.raises(ValidationError, match="留出集"):
        Disclosure.model_validate({**disclosure, "ic": ic})
    checked = Disclosure.model_validate({**disclosure, "ic": ic, "holdout_checked": True})
    assert checked.ic == DisclosureIc(window_h=24, value=0.05, t_adj=2.4, n_eff=180)


# ---------------------------------------------------------------- sentinel_stats
@pytest.mark.parametrize(
    ("filled", "tag"),
    [(0, "insufficient"), (29, "insufficient"), (30, "low_confidence"), (99, "low_confidence"),
     (100, "ok")],
)  # fmt: skip
def test_sample_tag_boundaries(filled: int, tag: str) -> None:
    assert sample_tag_of(filled) == tag


def test_sentinel_stats_sample_covers_every_state() -> None:
    block = build_sentinel_stats_block()
    windows = [w for row in block.rows for w in row.by_window]
    assert {w.sample_tag for w in windows} == {"insufficient", "low_confidence", "ok"}
    assert {row.source for row in block.rows} == {"live", "replay"}
    assert {row.dir for row in block.rows} == {-1, 0, 1}
    assert [row.n for row in block.rows] == sorted((r.n for r in block.rows), reverse=True)
    assert len(block.baseline) == 3 * len(block.windows_h), "线上两个周期 + 回放一个周期"
    for w in windows:
        if w.win_rate_pct is not None and w.ci_low_pct is not None and w.ci_high_pct is not None:
            assert w.ci_low_pct < w.win_rate_pct < w.ci_high_pct
            assert w.n_eff is not None
            assert 0 < w.n_eff <= w.filled


def test_edge_is_measured_against_the_baseline() -> None:
    block = build_sentinel_stats_block()
    base = {(b.source, b.period, b.window_h): b.avg_ret_pct for b in block.baseline}
    checked = 0
    for row in block.rows:
        for w in row.by_window:
            if w.edge_pct is None or w.avg_ret_pct is None:
                continue
            reference = base[(row.source, row.period, w.window_h)]
            assert reference is not None
            assert w.edge_pct == pytest.approx(w.avg_ret_pct - row.dir * reference, abs=0.006)
            checked += 1
    assert checked > 10


def _window(**patch: Any) -> dict[str, Any]:
    ok = next(r for r in build_sentinel_stats_block().rows if r.dir and r.n > 100)
    return {**_dump(ok.by_window[0]), **patch}


@pytest.mark.parametrize(
    ("patch", "message"),
    [
        ({"filled": 20}, "sample_tag"),
        ({"filled": 20, "sample_tag": "insufficient"}, "全为 null"),
        ({"ci_low_pct": None}, "区间"),
        ({"win_rate_pct": 101.0}, "less than or equal to 100"),
        ({"avg_abs_ret_pct": -0.1}, "greater than or equal to 0"),
    ],
)
def test_window_stats_constraints(patch: dict[str, Any], message: str) -> None:
    assert WindowStats.model_validate(_window())
    with pytest.raises(ValidationError, match=message):
        WindowStats.model_validate(_window(**patch))


def test_stats_row_and_block_constraints() -> None:
    block = _dump(build_sentinel_stats_block())
    row = block["rows"][0]
    with pytest.raises(ValidationError, match="无方向"):
        StatsRow.model_validate({**row, "dir": 0})
    with pytest.raises(ValidationError, match="filled"):
        StatsRow.model_validate({**row, "n": 5})
    with pytest.raises(ValidationError, match="n"):
        StatsRow.model_validate({**row, "n": 0})
    with pytest.raises(ValidationError, match="聚合键重复"):
        SentinelStatsBlock.model_validate({**block, "rows": [row, row]})
    with pytest.raises(ValidationError, match="windows_h"):
        SentinelStatsBlock.model_validate({**block, "windows_h": [4, 1, 24, 72]})
    short = {**row, "by_window": row["by_window"][:2]}
    with pytest.raises(ValidationError, match="by_window"):
        SentinelStatsBlock.model_validate({**block, "rows": [short]})
    with pytest.raises(ValidationError, match="baseline"):
        SentinelStatsBlock.model_validate({**block, "baseline": [block["baseline"][0]] * 2})
    with pytest.raises(ValidationError, match="n = 0"):
        BaselineRow.model_validate({**block["baseline"][0], "n": 0})
    empty = {**block, "rows": [], "baseline": []}
    assert SentinelStatsBlock.model_validate(empty).rows == ()
