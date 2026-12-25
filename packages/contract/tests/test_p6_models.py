"""P6 新增字段与模型的约束，以及样例对它们的覆盖与自洽。"""

from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel, ValidationError

from contract import (
    CALIBRATION_GAPS,
    FACTOR_IDS,
    MAX_SCORE_REPLAYED,
    BaselineRow,
    CalibrationProgress,
    EntrySide,
    EvidenceWindow,
    FactorEvidence,
    FactorRow,
    GroupFlow,
    HlEntryStats,
    LiqCalibration,
    PanoramaView,
    PivotContext,
    PivotPoint,
    RangeInfo,
    ScoreBlock,
    ScorerEvidence,
    ScoreView,
    SentinelStatsBlock,
    ShadowTrack,
    SpotRow,
    SqueezeBlock,
    SqueezeCandidate,
    StageEdge,
    StagePerf,
    SweptBand,
    TagGroup,
    TrackedBreakout,
    UnpairedRow,
    VersionTrack,
    parse_envelope,
)
from contract.samples import (
    P6_VARIANTS,
    build_chain_sentinel_stats_block,
    build_derivatives_block,
    build_hl_positions_block,
    build_liq_est_block,
    build_p6_variants,
    build_panorama_block,
    build_pivots_block,
    build_range_block,
    build_range_p6_block,
    build_score_block,
    build_sentinel_stats_block,
    build_squeeze_block,
)

HOUR_MS = 3_600_000
SPEC_FIELDS: dict[type[BaseModel], list[str]] = {
    TrackedBreakout: ["range", "breakout"],
    PivotContext: [
        "vol_x", "perp_net_btc", "spot_net_btc", "oi_chg_pct", "liq_long_usd_m",
        "liq_short_usd_m", "funding_pctile",
    ],
    HlEntryStats: ["ref_px", "long", "short", "since_ms", "min_addresses"],
    EntrySide: ["avg_px", "add_btc", "trapped_usd_m", "n"],
    GroupFlow: ["traded_net_btc", "enrolled_net_btc", "traded_n"],
    CalibrationProgress: [
        "days", "days_need", "volatile_days", "volatile_days_need", "last_try_ms", "blocked_by",
    ],
    UnpairedRow: ["sym", "binance", "okx", "price_diff_pct"],
    StageEdge: ["window_h", "n", "vs_btc_pct", "vs_peers_pct"],
    EvidenceWindow: [
        "window_h", "ic", "t_adj", "n_eff", "same_sign_folds", "folds", "passed_fdr",
    ],
    FactorEvidence: ["verdict", "windows"],
    ScorerEvidence: [
        "from_ms", "to_ms", "run_id", "data_hash", "verdict", "windows", "in_sample",
    ],
    ShadowTrack: ["since_ms", "days", "days_need", "agree_pct", "rows"],
    VersionTrack: [
        "scorer_version", "slots", "null_slots", "avg_coverage", "band_changes", "filled_24h",
        "aligned_ret_24h_pct",
    ],
}  # fmt: skip

ADDED_LATER: dict[type[BaseModel], set[str]] = {HlEntryStats: {"since_ms", "min_addresses"}}
"""同一个版本号里后补的键：带默认值 null，补之前推出的快照仍能读。"""


def _dump(model: BaseModel) -> dict[str, Any]:
    data: dict[str, Any] = model.model_dump(mode="json", by_alias=True)
    return data


def _refuses(model: type[BaseModel], data: dict[str, Any], patch: dict[str, Any], why: str) -> None:
    model.model_validate(data)
    with pytest.raises(ValidationError, match=why):
        model.model_validate({**data, **patch})


@pytest.mark.parametrize("model", list(SPEC_FIELDS), ids=lambda m: m.__name__)
def test_new_models_lock_their_fields(model: type[BaseModel]) -> None:
    assert list(model.model_fields) == SPEC_FIELDS[model]
    optional = {name for name, field in model.model_fields.items() if not field.is_required()}
    assert optional == ADDED_LATER.get(model, set()), "键必填，缺数据为 null"
    assert all(model.model_fields[name].default is None for name in optional)


def test_variant_fixtures_match_generator(fixtures_dir: Path) -> None:
    built = {e.block: e for e in build_p6_variants()}
    assert tuple(built) == P6_VARIANTS == ("range",)
    for block, envelope in built.items():
        raw = (fixtures_dir / "p6" / f"{block}.envelope.json").read_bytes()
        assert parse_envelope(block, raw) == envelope, (
            "夹具过期，请运行 uv run python -m contract.samples"
        )


# ---------------------------------------------------------------- 箱体
def test_range_samples_with_and_without_prior_breakout() -> None:
    plain = build_range_block()
    assert (plain.range_4h.prior_breakout, plain.range_1h.prior_breakout) == (None, None)
    assert plain.range_1h.breakout is not None
    assert plain.range_1h.breakout.tp1_on_break_bar is False

    box = build_range_p6_block().range_1h
    prior = box.prior_breakout
    assert box.in_range
    assert box.breakout is None
    assert prior is not None
    assert prior.range == box.prev_range, "新箱体的上一个箱体就是被这次破位结束的那个"
    assert box.start_ms is not None
    assert prior.breakout.brk_ms <= box.start_ms
    assert prior.breakout.age_h <= 48, "跟踪期以内才会给"
    assert prior.breakout.tp1_on_break_bar is True


def test_prior_breakout_constraints() -> None:
    boxed = _dump(build_range_p6_block().range_1h)
    outside = _dump(build_range_block().range_1h)
    prior = boxed["prior_breakout"]
    _refuses(RangeInfo, outside, {"prior_breakout": prior}, "prior_breakout")
    flipped = {**prior["range"], "exit_dir": -prior["range"]["exit_dir"]}
    _refuses(TrackedBreakout, prior, {"range": flipped}, "exit_dir")
    later = {**prior["breakout"], "brk_ms": prior["breakout"]["brk_ms"] + HOUR_MS}
    _refuses(TrackedBreakout, prior, {"breakout": later}, "brk_ms")


# ---------------------------------------------------------------- 拐点
def test_pivot_context_sample() -> None:
    points = [p for level in build_pivots_block().levels for p in level.confirmed]
    contexts = [p.context for p in points]
    assert None in contexts, "要有一个没有特征的旧拐点"
    given = [_dump(c) for c in contexts if c is not None]
    assert any(all(v is not None for v in row.values()) for row in given)
    assert any(any(v is None for v in row.values()) for row in given), "要有一个部分为 null 的"
    newest = build_pivots_block().levels[0].confirmed[-1]
    assert newest.context is not None


def test_pivot_context_constraints() -> None:
    point = next(p for p in build_pivots_block().levels[0].confirmed if p.context is not None)
    assert point.context is not None
    context = _dump(point.context)
    blank = dict.fromkeys(context)
    one = {**blank, "funding_pctile": 0.0}
    assert PivotContext.model_validate(one).funding_pctile == 0
    _refuses(PivotContext, context, blank, "全为 null")
    _refuses(PivotContext, one, {"liq_long_usd_m": 1.0}, "强平额")
    _refuses(PivotContext, context, {"funding_pctile": 101.0}, "less than or equal to 100")
    _refuses(PivotContext, context, {"vol_x": -0.1}, "greater than or equal to 0")
    assert PivotPoint.model_validate({**_dump(point), "context": None}).context is None


# ---------------------------------------------------------------- 衍生品
def test_wall_coverage_sample_contains_every_wall() -> None:
    block = build_derivatives_block()
    for row in block.spot:
        assert row.wall_covered_pct is not None
        for wall in row.walls:
            distance = abs(wall.price / 97_380.0 - 1) * 100
            assert distance <= row.wall_covered_pct, (row.venue, wall.price)
    _refuses(SpotRow, _dump(block.spot[0]), {"wall_covered_pct": 0}, "greater than 0")


# ---------------------------------------------------------------- 全景图
def test_live_candle_sample_sits_right_of_the_grid() -> None:
    views = {v.id: v for v in build_panorama_block().views}
    assert views["1h"].live_candle is None, "1 分钟列没有更细的已收盘条可合成"
    for name, view in views.items():
        if name == "1h":
            continue
        assert view.live_candle is not None
        open_ms, _, high, low, *_ = view.live_candle
        assert open_ms == view.start_ms + view.cols * view.col_ms
        assert low < high
        assert view.candles[-1][0] == open_ms - view.col_ms


def test_live_candle_must_open_at_the_right_edge() -> None:
    view = _dump(build_panorama_block().views[1])
    candle = view["live_candle"]
    for moved in (candle[0] - view["col_ms"], candle[0] + view["col_ms"]):
        _refuses(PanoramaView, view, {"live_candle": [moved, *candle[1:]]}, "live_candle")


def test_hl_entry_sample_covers_none_one_side_and_both() -> None:
    entries = {v.id: v.hl_entry for v in build_panorama_block().views}
    assert entries["1h"] is None
    sides = {
        name: (stats.long is not None, stats.short is not None)
        for name, stats in entries.items()
        if stats is not None
    }
    assert (True, True) in sides.values()
    assert {(True, False), (False, True)} & set(sides.values())
    for stats in entries.values():
        for side in () if stats is None else (stats.long, stats.short):
            if side is not None and stats is not None:
                assert side.n >= (stats.min_addresses or 0) == 5, "户数少于下限的一侧应为 null"
                assert side.trapped_usd_m <= side.add_btc * stats.ref_px / 1e6 + 1e-3
    week, day = entries["7d"], entries["24h"]
    assert week is not None
    assert day is not None
    assert week.long is not None
    assert week.long.trapped_usd_m > 0
    if day.long is not None:
        assert week.long.add_btc >= day.long.add_btc, "窗口更长，加仓只多不少"


def test_hl_entry_sample_says_since_when_and_why_not() -> None:
    views = {view.id: view for view in build_panorama_block().views}
    assert views["1h"].hl_entry_gap == "few_addresses"
    for view in views.values():
        assert (view.hl_entry is None) != (view.hl_entry_gap is None), "有统计或有原因，必居其一"
    day, week = views["24h"].hl_entry, views["7d"].hl_entry
    assert day is not None
    assert week is not None
    assert day.since_ms == views["24h"].start_ms, "追踪早于左边界：从左边界算起"
    assert week.since_ms is not None
    assert week.since_ms > views["7d"].start_ms, "7 天窗口的开头还没有追踪"


def test_hl_entry_gap_and_since_constraints() -> None:
    view = _dump(build_panorama_block().views[-1])
    _refuses(PanoramaView, view, {"hl_entry_gap": "few_addresses"}, "hl_entry_gap")
    for gap in ("source_off", "mark_stale", "few_addresses", None):
        found = PanoramaView.model_validate({**view, "hl_entry": None, "hl_entry_gap": gap})
        assert found.hl_entry_gap == gap
    _refuses(PanoramaView, view, {"hl_entry": None, "hl_entry_gap": "unknown"}, "Input should be")
    end_ms = view["start_ms"] + view["cols"] * view["col_ms"]
    for since_ms in (view["start_ms"] - 1, end_ms):
        _refuses(PanoramaView, view, {"hl_entry": {**view["hl_entry"], "since_ms": since_ms}},
                 "since_ms")  # fmt: skip
    for since_ms in (view["start_ms"], end_ms - 1, None):
        entry = {**view["hl_entry"], "since_ms": since_ms}
        PanoramaView.model_validate({**view, "hl_entry": entry})


def test_hl_entry_sides_reach_the_floor() -> None:
    stats = build_panorama_block().views[-1].hl_entry
    assert stats is not None
    data = _dump(stats)
    low = min(side["n"] for side in (data["long"], data["short"]))
    HlEntryStats.model_validate({**data, "min_addresses": low})
    _refuses(HlEntryStats, data, {"min_addresses": low + 1}, "min_addresses")
    HlEntryStats.model_validate({**data, "min_addresses": None})


def test_hl_entry_constraints() -> None:
    stats = build_panorama_block().views[-1].hl_entry
    assert stats is not None
    data = _dump(stats)
    assert HlEntryStats.model_validate({**data, "short": None}).short is None
    _refuses(HlEntryStats, data, {"long": None, "short": None}, "至少一侧")
    for patch in ({"n": 0}, {"add_btc": 0}, {"avg_px": 0}, {"trapped_usd_m": -1}):
        _refuses(EntrySide, data["long"], patch, "greater than")


# ---------------------------------------------------------------- 链上持仓
def test_tag_group_sample_adds_up() -> None:
    block = build_hl_positions_block()
    price = block.price
    assert price is not None
    for group in block.tags:
        assert group.long_n is not None
        assert group.short_n is not None
        assert group.long_n + group.short_n == group.n
        assert group.long_avg_px is not None
        assert group.short_avg_px is not None
        long_pnl = group.long_usd_m * (1 - group.long_avg_px / price)
        short_pnl = group.short_usd_m * (group.short_avg_px / price - 1)
        assert group.long_upnl_usd_m == pytest.approx(long_pnl, abs=0.01), group.tag
        assert group.short_upnl_usd_m == pytest.approx(short_pnl, abs=0.01), group.tag
        for pct, n in ((group.long_win_pct, group.long_n), (group.short_win_pct, group.short_n)):
            assert pct is not None
            assert pct * n / 100 == pytest.approx(round(pct * n / 100), abs=0.05), group.tag
        assert group.flow_1h is not None
        assert group.flow_24h is not None
        assert group.flow_1h.traded_n <= group.flow_24h.traded_n
    assert any(g.flow_24h is not None and g.flow_24h.enrolled_net_btc for g in block.tags)


def test_tag_group_flows_agree_with_listed_moves() -> None:
    """常盈利群体近 1 小时只有样例动向里的那一笔开空；净变化与它对得上。"""
    block = build_hl_positions_block()
    smart = block.tags[0]
    opened = [
        e for e in block.smart_events if e.tag == "smart" and e.ts_ms >= block.as_of_ms - HOUR_MS
    ]
    assert [(e.action, e.side) for e in opened] == [("open", "short")]
    assert smart.flow_1h == GroupFlow(
        traded_net_btc=-opened[0].delta_btc, enrolled_net_btc=0.0, traded_n=1
    )


def test_tag_group_constraints() -> None:
    group = _dump(build_hl_positions_block().tags[0])
    _refuses(TagGroup, group, {"long_n": None}, "同时")
    _refuses(TagGroup, group, {"long_n": group["long_n"] + 1}, "合计")
    unknown = {**group, "long_n": None, "short_n": None}
    assert TagGroup.model_validate(unknown).long_n is None
    blank = {"short_n": 0, "short_avg_px": None, "short_win_pct": None, "short_upnl_usd_m": 0.0}
    one_side = {**group, "long_n": group["n"], **blank}
    assert TagGroup.model_validate(one_side).short_avg_px is None
    _refuses(TagGroup, one_side, {"short_avg_px": 97_000.0}, "没有空头")
    _refuses(TagGroup, one_side, {"short_win_pct": 0.0}, "没有空头")
    mirrored = {**group, "long_n": 0, "short_n": group["n"], "long_avg_px": None}
    _refuses(TagGroup, {**mirrored, "long_win_pct": None}, {"long_win_pct": 0.0}, "没有多头")


def test_empty_tag_group_is_valid() -> None:
    """群体里暂时没人持仓是常态：户数给 0，均价与占比给 null，净变化照给。"""
    flow = {"traded_net_btc": -3.5, "enrolled_net_btc": 0.0, "traded_n": 1}
    group = TagGroup.model_validate(
        {
            "tag": "mm", "n": 0, "long_usd_m": 0.0, "short_usd_m": 0.0, "long_n": 0, "short_n": 0,
            "long_upnl_usd_m": 0.0, "short_upnl_usd_m": 0.0, "flow_1h": flow, "flow_24h": None,
        }
    )  # fmt: skip
    assert (group.long_n, group.long_avg_px, group.long_win_pct) == (0, None, None)


# ---------------------------------------------------------------- 清算估算
def test_calibration_progress_sample() -> None:
    calibration = build_liq_est_block().calibration
    progress = calibration.progress
    assert calibration.status == "uncalibrated"
    assert progress is not None
    assert (progress.days_need, progress.volatile_days_need) == (30, 5)
    assert progress.days < progress.days_need
    assert progress.blocked_by == ("days", "volatile_days")
    assert progress.last_try_ms is not None


def test_calibration_progress_constraints() -> None:
    calibration = _dump(build_liq_est_block().calibration)
    progress = calibration["progress"]
    assert CALIBRATION_GAPS == ("days", "volatile_days", "lift", "spearman", "params", "no_data")
    for bad in (["volatile_days", "days"], ["days", "days"]):
        _refuses(CalibrationProgress, progress, {"blocked_by": bad}, "顺序")
    _refuses(LiqCalibration, calibration, {"status": "calibrated"}, "blocked_by")
    done = {**calibration, "status": "calibrated", "progress": {**progress, "blocked_by": []}}
    assert LiqCalibration.model_validate(done).status == "calibrated"


def test_swept_range_sample() -> None:
    """一个桶扫完的与跨桶的都要有：跨桶的那条，最重一档不等于整段范围。"""
    rows = build_liq_est_block().swept
    assert {row.end_ms == row.ts_ms for row in rows} == {True, False}
    for row in rows:
        assert row.end_ms is not None
        assert (row.end_ms - row.ts_ms) % (5 * 60_000) == 0
        assert row.px_lo is not None
        assert row.px_hi is not None
        assert row.px_lo <= row.px < row.px_hi


def test_swept_range_constraints() -> None:
    row = _dump(build_liq_est_block().swept[0])
    _refuses(SweptBand, row, {"end_ms": row["ts_ms"] - 1}, "end_ms")
    _refuses(SweptBand, row, {"px_lo": None}, "同时")
    _refuses(SweptBand, row, {"px_hi": None}, "同时")
    for bad in ({"px_lo": row["px"] + 1}, {"px_hi": row["px"]}):
        _refuses(SweptBand, row, bad, "最重一档")
    kept = {k: v for k, v in row.items() if k not in {"end_ms", "px_lo", "px_hi"}}
    old = SweptBand.model_validate(kept)
    assert (old.end_ms, old.px_lo, old.px_hi) == (None, None, None), "不拿 ts_ms 与 px 冒充"


# ---------------------------------------------------------------- 妖币雷达
def test_missing_factors_sample() -> None:
    rows = build_squeeze_block().candidates
    missing = {c.sym: c.missing_factors for c in rows if c.missing_factors}
    assert missing == {"QUILL": ("f3", "f4", "f5")}
    for c in rows:
        assert c.missing_factors is not None, "本轮的候选一定知道缺哪几项；空元组表示都有"
    quill = next(c for c in rows if c.sym == "QUILL").factor_scores
    assert (quill.f3, quill.f4, quill.f5) == (20, 14, 0), "只缺一项的因子，剩下那项照常计分"


def test_missing_factors_constraints() -> None:
    row = _dump(build_squeeze_block().candidates[0])
    assert FACTOR_IDS == ("f1", "f2", "f3", "f4", "f5", "f6")
    for bad in (["f3", "f2"], ["f2", "f2"]):
        _refuses(SqueezeCandidate, row, {"missing_factors": bad}, "升序")
    _refuses(SqueezeCandidate, row, {"missing_factors": ["f7"]}, "missing_factors")


def test_unpaired_sample() -> None:
    block = build_squeeze_block()
    limit = block.rules.dual.max_price_diff_pct
    assert limit == 5
    for dual in block.dual:
        diff = (dual.okx.price / dual.binance.price - 1) * 100
        assert dual.price_diff_pct == pytest.approx(diff, abs=1e-4)
        assert abs(diff) <= limit
    (row,) = block.unpaired
    assert row.price_diff_pct == pytest.approx((row.okx.price / row.binance.price - 1) * 100, 1e-3)
    listed = [c for c in block.candidates if c.sym == row.sym]
    assert {c.exchange for c in listed} == {"binance", "okx"}
    assert not any(c.is_dual for c in listed)


def test_unpaired_constraints() -> None:
    block = _dump(build_squeeze_block())
    (row,) = block["unpaired"]
    near = {**row, "sym": "NEAR", "price_diff_pct": -20.0}
    ok = SqueezeBlock.model_validate({**block, "unpaired": [row, near]})
    assert [r.price_diff_pct for r in ok.unpaired] == [row["price_diff_pct"], -20.0]
    _refuses(SqueezeBlock, block, {"unpaired": [near, row]}, "降序")
    paired = {**row, "sym": block["dual"][0]["sym"]}
    _refuses(SqueezeBlock, block, {"unpaired": [paired]}, "dual")
    _refuses(SqueezeBlock, block, {"unpaired": [{**row, "price_diff_pct": -4.9999}]}, "max_price")
    # 5.00003% 超过阈值、没有配对，发布时舍入成 5.0：一行的舍入不能让整个块发不出去。
    rounded = {**row, "price_diff_pct": round(-5.00003, 4)}
    assert SqueezeBlock.model_validate({**block, "unpaired": [rounded]}).unpaired
    rules = {**block["rules"], "dual": {**block["rules"]["dual"], "max_price_diff_pct": None}}
    loose = {**block, "rules": rules, "unpaired": [{**row, "price_diff_pct": 0.1}]}
    assert SqueezeBlock.model_validate(loose).unpaired


def test_outcome_benchmarks_sample() -> None:
    outcomes = [
        o
        for s in build_squeeze_block().signals
        for o in (s.outcomes.h4, s.outcomes.h24, s.outcomes.h48, s.outcomes.h72)
        if o is not None
    ]
    assert any(o.btc_ret_pct is not None and o.peers_ret_pct is not None for o in outcomes)
    assert any(o.btc_ret_pct is not None and o.peers_ret_pct is None for o in outcomes)
    assert any(o.btc_ret_pct is None and o.peers_ret_pct is None for o in outcomes)


def test_stage_edges_sample() -> None:
    block = build_squeeze_block()
    edges = [(row, edge) for row in block.stage_perf for edge in row.edges]
    assert any(e.vs_btc_pct is not None and e.vs_peers_pct is not None for _, e in edges)
    assert any(e.n < 30 and e.vs_btc_pct is None for _, e in edges)
    for row in block.stage_perf:
        assert [e.window_h for e in row.edges] == [w.window_h for w in row.by_window]
        if row.period_d != 7:
            continue
        mine = [s for s in block.signals if s.stage_code == row.stage_code]
        for edge in row.edges:
            done = [getattr(s.outcomes, f"h{edge.window_h}") for s in mine]
            both = [o for o in done if o and None not in (o.btc_ret_pct, o.peers_ret_pct)]
            assert edge.n == len(both), (row.stage_code, edge.window_h)


def test_stage_edge_constraints() -> None:
    row = _dump(next(r for r in build_squeeze_block().stage_perf if r.edges[0].n >= 30))
    edge = row["edges"][0]
    filled = row["by_window"][0]["filled"]
    _refuses(StageEdge, edge, {"n": 29}, "null")
    assert StageEdge.model_validate({**edge, "vs_peers_pct": None}).vs_btc_pct is not None
    _refuses(StagePerf, row, {"edges": [edge, edge]}, "升序")
    _refuses(StagePerf, row, {"edges": [{**edge, "n": filled + 1}]}, "filled")
    _refuses(StagePerf, row, {"edges": [{**edge, "window_h": 12}]}, "窗口")


# ---------------------------------------------------------------- 评分
def test_factor_evidence_sample_covers_every_verdict() -> None:
    rows = build_score_block().factors
    found = {r.evidence.verdict for r in rows if r.evidence is not None}
    assert found == {"supports", "opposite", "not_significant", "insufficient"}
    assert any(r.evidence is None for r in rows)
    for row in rows:
        if row.evidence is None or row.sign == 0:
            continue
        passed = [w for w in row.evidence.windows if w.passed_fdr]
        expected = {"supports": 1, "opposite": -1}.get(row.evidence.verdict)
        assert bool(passed) == (expected is not None), row.id
        assert all(w.ic * row.sign * (expected or 0) > 0 for w in passed), row.id


def test_registered_directions_and_bound_factor_sets_in_the_sample() -> None:
    block = build_score_block()
    assert all(row.prior_sign is not None for row in block.factors)
    assert any(row.prior_sign == 0 and row.evidence for row in block.factors)
    assert block.shadow is not None
    bound = (block.live.factor_set_version, block.shadow.factor_set_version)
    assert bound == ("factors-v1", "factors-v2")
    assert block.factor_set_version == "factors-v2", "因子表用的是面板那一套，不是线上评分绑定的"
    row = _dump(block.factors[0])
    _refuses(FactorRow, row, {"prior_sign": 2}, "Input should be")
    _refuses(ScoreView, _dump(block.live), {"factor_set_version": ""}, "at least 1")


def test_evidence_constraints() -> None:
    rows = build_score_block().factors
    evidence = _dump(next(r.evidence for r in rows if r.evidence and r.evidence.windows))
    window = evidence["windows"][0]
    empty: dict[str, Any] = {"verdict": "insufficient", "windows": []}
    assert FactorEvidence.model_validate(empty).windows == ()
    for verdict in ("supports", "opposite", "not_significant"):
        _refuses(FactorEvidence, empty, {"verdict": verdict}, "至少一个窗口")
    _refuses(FactorEvidence, evidence, {"windows": [window, window]}, "升序")
    _refuses(EvidenceWindow, window, {"ic": 1.2}, "less than or equal to 1")
    _refuses(EvidenceWindow, window, {"folds": 0}, "greater than 0")
    _refuses(EvidenceWindow, window, {"same_sign_folds": window["folds"] + 1}, "same_sign_folds")


def test_scorer_evidence_sample_and_constraints() -> None:
    block = build_score_block()
    assert block.live.evidence is not None
    assert block.shadow is not None
    assert block.shadow.evidence is not None
    assert (block.live.evidence.in_sample, block.shadow.evidence.in_sample) == (False, True)
    data = _dump(block.live.evidence)
    window = data["windows"][0]
    assert ScorerEvidence.model_validate({**data, "windows": []}).windows == ()
    _refuses(ScorerEvidence, data, {"windows": [window, window]}, "升序")


def test_sample_evidence_stays_inside_the_development_span() -> None:
    """2025-07-31 之后的留出集没有打开过，样例里的训练与检验区间都不能越过它。"""
    block = build_score_block()
    assert block.shadow is not None
    assert not block.disclosure.holdout_checked
    spans = (block.live.evidence, block.shadow.evidence, block.shadow.trained)
    for span in spans:
        assert span is not None
        assert span.from_ms < span.to_ms <= 1_753_920_000_000


def test_shadow_track_sample_and_constraints() -> None:
    block = build_score_block()
    track = block.shadow_track
    assert track is not None
    assert block.shadow is not None
    assert [r.scorer_version for r in track.rows] == [
        block.live.scorer_version,
        block.shadow.scorer_version,
    ]
    assert track.since_ms >= block.disclosure.live_since_ms
    assert track.days == (block.as_of_ms - track.since_ms) // (24 * HOUR_MS)
    returns = [r.aligned_ret_24h_pct for r in track.rows]
    assert sum(v is None for v in returns) == 1, "要各有一版：样本够与不够"

    data = _dump(track)
    enough = next(r for r in data["rows"] if r["filled_24h"] >= 30)
    _refuses(VersionTrack, enough, {"filled_24h": 29}, "null")
    _refuses(VersionTrack, enough, {"null_slots": enough["slots"] + 1}, "null_slots")
    _refuses(ShadowTrack, data, {"rows": data["rows"][:1]}, "rows")
    raw = _dump(block)
    swapped = {**data, "rows": list(reversed(data["rows"]))}
    _refuses(ScoreBlock, raw, {"shadow_track": swapped}, "线上、影子")
    _refuses(ScoreBlock, raw, {"shadow": None}, "线上、影子")


def test_replayed_sample_and_constraints() -> None:
    block = build_score_block()
    assert 0 < len(block.replayed) <= MAX_SCORE_REPLAYED == 180
    assert block.replayed[-1].ts_ms < block.disclosure.live_since_ms, "上线之后的格不需要补算"
    raw = _dump(block)
    points = raw["replayed"]
    _refuses(ScoreBlock, raw, {"replayed": list(reversed(points))}, "升序")
    _refuses(ScoreBlock, raw, {"replayed": [*points, raw["history"][0]]}, "重叠")
    many = [{**points[0], "ts_ms": i} for i in range(MAX_SCORE_REPLAYED + 1)]
    _refuses(ScoreBlock, raw, {"replayed": many}, "at most 180")


# ---------------------------------------------------------------- 哨兵事后表现
def test_replay_rows_are_measured_against_their_own_baseline() -> None:
    block = build_sentinel_stats_block()
    base = {(b.source, b.period, b.window_h): b for b in block.baseline}
    assert {b.source for b in block.baseline} == {"live", "replay"}
    for row in block.rows:
        for cell in row.by_window:
            ref = base[(row.source, row.period, cell.window_h)].avg_ret_pct
            if cell.edge_pct is None or cell.avg_ret_pct is None:
                continue
            assert ref is not None
            assert cell.edge_pct == pytest.approx(cell.avg_ret_pct - row.dir * ref, abs=0.006)
    assert {b.source for b in build_chain_sentinel_stats_block().baseline} == {"live"}


def test_baseline_key_includes_the_source() -> None:
    raw = _dump(build_sentinel_stats_block())
    live = raw["baseline"][0]
    _refuses(SentinelStatsBlock, raw, {"baseline": [live, live]}, "重复")
    pair = [live, {**live, "source": "replay"}]
    assert len(SentinelStatsBlock.model_validate({**raw, "baseline": pair}).baseline) == 2
    with pytest.raises(ValidationError, match="source"):
        BaselineRow.model_validate({**live, "source": "paper"})
