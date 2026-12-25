"""规则文件：默认值能加载、与契约样例一致、写错即报错。"""

from __future__ import annotations

import json
from collections.abc import Callable
from importlib import resources
from pathlib import Path
from typing import Any

import pytest

from chain import rules as r
from chain.domain import HL_TIERS
from chain.errors import RuleFileError
from chain.rules.bundle import RULE_FILES
from contract.samples import (
    build_cex_positions_block,
    build_chain_ladder_block,
    build_hl_positions_block,
    build_liq_est_block,
    build_panorama_block,
)

BUNDLE = r.load_chain_rules()

PARSERS: dict[str, Callable[[str | bytes], Any]] = {
    "hl_universe_v1.json": r.parse_hl_universe,
    "hl_calc_v1.json": r.parse_hl_calc,
    "profiles_v1.json": r.parse_profiles,
    "cex_v1.json": r.parse_cex_rules,
    "liq_est_v1.json": r.parse_liq_est_rules,
    "panorama_v1.json": r.parse_panorama_rules,
    "chain_ladder_v1.json": r.parse_chain_ladder,
    "chain_sentinels_v1.json": r.parse_chain_sentinels,
}


def _default(name: str) -> dict[str, Any]:
    raw = resources.files("chain.rules").joinpath(name).read_text(encoding="utf-8")
    data: dict[str, Any] = json.loads(raw)
    return data


def _patched(name: str, path: str, value: Any) -> str:
    data = _default(name)
    node: Any = data
    *parents, leaf = path.split(".")
    for part in parents:
        node = node[int(part)] if part.isdigit() else node[part]
    if value is _DELETE:
        del node[leaf]
    else:
        node[leaf] = value
    return json.dumps(data)


_DELETE = object()


def test_all_rule_files_are_registered() -> None:
    packaged = {
        entry.name
        for entry in resources.files("chain.rules").iterdir()
        if entry.name.endswith(".json")
    }
    assert packaged == set(RULE_FILES) == set(PARSERS)


# ---------------------------------------------------------------- 权重预算


def test_budget_numbers_match_the_spec() -> None:
    budget = BUNDLE.universe.budget
    assert budget.rate_per_min == pytest.approx(860)
    assert budget.rate_per_s == pytest.approx(860 / 60)
    assert budget.burst + budget.rate_per_min <= 1060
    assert budget.quotas_per_min.total == 860
    assert budget.quotas_per_min.of("event") == 180
    assert budget.quotas_per_min.of("cold") is None
    # 各类别的配额要够用：热层 300 个地址每 120 秒一次、权重 2，恰好 300 / 分。
    tiers, weight = BUNDLE.universe.tiers, budget.weights.account
    assert tiers.hot_n * weight * 60 / tiers.hot_s == budget.quotas_per_min.hot
    assert tiers.warm_n * weight * 60 / tiers.warm_s == budget.quotas_per_min.warm
    assert BUNDLE.universe.event.max_per_min * weight == budget.quotas_per_min.event


def test_tier_helpers() -> None:
    tiers, freshness = BUNDLE.universe.tiers, BUNDLE.universe.freshness_s
    assert [tiers.interval_s(t) for t in HL_TIERS] == [120, 600, 1800, 604_800]
    assert [freshness.limit_s(t) for t in HL_TIERS] == [180, 900, 2700, None]


# ---------------------------------------------------------------- 与契约样例一致


def test_versions_match_the_samples() -> None:
    hl, cex, liq = build_hl_positions_block(), build_cex_positions_block(), build_liq_est_block()
    assert hl.rule_version == BUNDLE.hl_calc.rule_version
    assert hl.profile_rule_version == BUNDLE.profiles.rule_version
    assert cex.rule_version == BUNDLE.cex.rule_version
    assert liq.rule_version == BUNDLE.liq_est.rule_version
    assert build_panorama_block().rule_version == BUNDLE.panorama.rule_version


def test_hl_labels_and_map_parameters_match_the_samples() -> None:
    hl = build_hl_positions_block()
    assert hl.liq_map is not None
    assert hl.liq_map.magnet is not None
    assert hl.cost_bands is not None
    rules = BUNDLE.hl_calc
    assert (hl.liq_map.bin_usd, hl.liq_map.min_pos_usd, hl.liq_map.range_pct) == (
        rules.liq_map.bin_usd, rules.liq_map.min_pos_usd, rules.liq_map.range_pct,
    )  # fmt: skip
    assert hl.liq_map.magnet.range_pct == rules.magnet.range_pct
    assert {b.state_label for b in hl.cost_bands} <= set(rules.cost_band.labels.values())
    assert all(b.state_label == rules.cost_band.labels[b.state_code] for b in hl.cost_bands)
    assert {b.hi - b.lo for b in hl.cost_bands} == {rules.cost_band.width_usd}


def test_cex_texts_match_the_samples() -> None:
    cex, rules = build_cex_positions_block(), BUNDLE.cex
    assert cex.tilt.notes == rules.tilt.notes
    assert cex.tilt.consensus.z_min == rules.tilt.z_min
    labels = rules.display.status_labels
    assert all(i.status_label == labels[i.status] for v in cex.batches for i in v.items)
    assert [u.model_dump() for u in cex.unavailable] == [u.model_dump() for u in rules.unavailable]
    assert {v.lots.window_h for v in cex.batches if v.lots} == {rules.lots.window_h}


def test_liq_est_parameters_match_the_samples() -> None:
    block, rules = build_liq_est_block(), BUNDLE.liq_est
    assert block.disclaimer == rules.disclaimer
    assert [u.model_dump() for u in block.unavailable] == [
        u.model_dump() for u in rules.unavailable
    ]
    for profile in block.profiles:
        spec = rules.profiles[profile.id]
        assert (profile.window_h, profile.half_life_h) == (spec.window_h, spec.half_life_h)
        assert [(x.lev, x.w) for x in profile.leverage] == [(x.lev, x.w) for x in spec.leverage]
        assert {m.venue: m.mmr for m in profile.mmr} == {
            venue: fallback.mmr for venue, fallback in rules.mmr_fallback.items()
        }


def test_panorama_grid_matches_the_samples() -> None:
    block, rules = build_panorama_block(), BUNDLE.panorama
    assert block.primary_venue == rules.primary.key
    for view, spec in zip(block.views, rules.views, strict=True):
        assert (view.id, view.col_ms, view.cols, view.bin_usd) == (
            spec.id, spec.col_min * 60_000, spec.cols, spec.bin_usd,
        )  # fmt: skip
        assert (view.quad is None) == (spec.col_min < rules.quad_min_col_min)
        assert view.big is not None
        assert view.big.tiers_usd == rules.big.tiers_usd
        assert view.hl is not None
        assert view.hl.min_pos_usd == rules.hl.min_pos_usd
        assert view.net is not None
        assert view.net.venues_used == tuple(s.key for s in rules.net_series)


def test_ladder_priorities_match_the_samples() -> None:
    block, rules = build_chain_ladder_block(), BUNDLE.ladder
    assert (block.bucket_usd, block.view_pct) == (rules.bucket_usd, rules.view_pct)
    assert [c.model_dump() for c in block.categories] == [c.model_dump() for c in rules.categories]
    items = (*block.upcoming, *block.past)
    assert all((i.strength == "high") == (i.priority >= rules.strength_high_min) for i in items)

    def used(cat: str) -> set[int]:
        return {i.priority for i in items if i.cat == cat}

    prio = rules.priority
    assert used("hl_liq") <= set(prio.hl_liq)
    assert used("hl_cost") <= set(prio.hl_cost)
    bonus = prio.liq_est_resonance_bonus
    base = {p for by_strength in prio.liq_est.values() for p in by_strength.values()}
    assert used("liq_est") <= base | {p + bonus for p in base}
    assert used("hl_liq_past") == {prio.hl_liq_past}
    smart = {*prio.hl_smart.by_tag.values(), prio.hl_smart.untagged}
    assert used("hl_smart") <= smart | {p + prio.hl_smart.whale_bonus for p in smart}
    assert used("liq_est_swept") == {prio.liq_est_swept}
    assert used("cex_batch") <= set(prio.cex_batch.values())


# ---------------------------------------------------------------- 写错即报错


BAD_VALUES = [
    ("hl_universe_v1.json", "budget.burst", 600, "撞限流"),
    ("hl_universe_v1.json", "budget.burst", 19, "单次请求"),
    ("hl_universe_v1.json", "budget.quotas_per_min.hot", 301, "配额之和"),
    ("hl_universe_v1.json", "budget.target_share", 0.03, "没有余量"),
    ("hl_universe_v1.json", "budget.priority", ["event"], "全部类别"),
    ("hl_universe_v1.json", "freshness_s.warm", 600, "总是过期"),
    ("hl_universe_v1.json", "ctx.fallback_poll_s", 180, "max_age_s"),
    ("hl_universe_v1.json", "seed.enabled", True, "署名"),
    ("hl_universe_v1.json", "pinned", ["0xABC"], "小写"),
    ("hl_universe_v1.json", "pinned", ["0x" + "a" * 40] * 2, "重复"),
    ("hl_universe_v1.json", "user_stream.max_addresses", 11, "user_stream"),
    ("hl_calc_v1.json", "coverage.census_below_pct", 70, "census_below_pct"),
    ("hl_calc_v1.json", "magnet.range_pct", 21, "magnet.range_pct"),
    ("hl_calc_v1.json", "magnet.min_coverage_pct", 50, "min_coverage_pct"),
    ("hl_calc_v1.json", "cost_band.labels.mixed", _DELETE, "labels"),
    ("hl_calc_v1.json", "events.max_smart", 41, "max_smart"),
    ("profiles_v1.json", "short_window_days", 30, "short_window_days"),
    ("profiles_v1.json", "weak.max_win_rate_pct", 60, "胜率"),
    ("profiles_v1.json", "stage", "final", "stage"),
    ("cex_v1.json", "direction.conf_mid", 0.1, "conf_mid"),
    ("cex_v1.json", "cost.lo_pct", 85, "lo_pct"),
    ("cex_v1.json", "display.status_labels.fresh", "", "status_labels"),
    ("cex_v1.json", "tilt.baseline.okx", _DELETE, "tilt"),
    ("cex_v1.json", "oi_side_factor.bybit", _DELETE, "oi_side_factor"),
    ("cex_v1.json", "lots.window_h", 48, "window_h"),
    ("cex_v1.json", "baseline.min_hours", 721, "min_hours"),
    ("liq_est_v1.json", "profiles.short.leverage.0.w", 0.4, "合计"),
    ("liq_est_v1.json", "profiles.short.leverage.0.lev", 60, "升序"),
    ("liq_est_v1.json", "profiles.major", _DELETE, "profiles"),
    ("liq_est_v1.json", "mmr_fallback.okx", _DELETE, "mmr_fallback"),
    ("liq_est_v1.json", "taker_share.default", 0.9, "default"),
    ("liq_est_v1.json", "bands.smooth_bins", 4, "奇数"),
    ("liq_est_v1.json", "bands.med_pct", 90, "med_pct"),
    ("liq_est_v1.json", "bands.out_bin_usd", 240, "整数倍"),
    ("liq_est_v1.json", "step_min", 1, "step_min"),
    ("panorama_v1.json", "views.0.col_min", 7, "1440"),
    ("panorama_v1.json", "views.0.bin_usd", 100, "bin_usd"),
    ("panorama_v1.json", "views.0.id", "4h", "views"),
    ("panorama_v1.json", "hl.entry_min_addresses", 0, "entry_min_addresses"),
    ("panorama_v1.json", "hl.entry_min_addresses", _DELETE, "entry_min_addresses"),
    ("panorama_v1.json", "big.tiers_usd", [5e5, 1e5, 1e6], "升序"),
    ("panorama_v1.json", "big.store_bin_usd", 30, "整除"),
    ("chain_ladder_v1.json", "priority.hl_liq", [70, 82], "从高到低"),
    ("chain_ladder_v1.json", "priority.liq_est.short.med", _DELETE, "四个优先级"),
    ("chain_ladder_v1.json", "priority.cex_batch.low", _DELETE, "三个优先级"),
    ("chain_ladder_v1.json", "priority.hl_smart.by_tag.mm", _DELETE, "四个标签"),
    ("chain_ladder_v1.json", "categories.0.id", "hl_cost", "categories"),
]


@pytest.mark.parametrize(("name", "path", "value", "message"), BAD_VALUES)
def test_semantic_mistakes_are_rejected(name: str, path: str, value: Any, message: str) -> None:
    with pytest.raises(RuleFileError, match=message):
        PARSERS[name](_patched(name, path, value))


@pytest.mark.parametrize("name", sorted(PARSERS))
def test_unknown_missing_and_broken_files_are_rejected(name: str) -> None:
    parse = PARSERS[name]
    parse(json.dumps(_default(name)))
    with pytest.raises(RuleFileError):
        parse(_patched(name, "surprise", 1))
    with pytest.raises(RuleFileError):
        parse(_patched(name, "rule_version", _DELETE))
    with pytest.raises(RuleFileError):
        parse("{not json")


# ---------------------------------------------------------------- 覆盖目录


def test_directory_overrides_only_the_files_it_contains(tmp_path: Path) -> None:
    text = _patched("cex_v1.json", "rule_version", "cex-rules-custom")
    (tmp_path / "cex_v1.json").write_text(text, encoding="utf-8")
    loaded = r.load_chain_rules(tmp_path)
    assert loaded.cex.rule_version == "cex-rules-custom"
    assert loaded.hl_calc == BUNDLE.hl_calc


def test_missing_directory_and_unreadable_file(tmp_path: Path) -> None:
    with pytest.raises(RuleFileError, match="不是目录"):
        r.load_chain_rules(tmp_path / "nope")
    with pytest.raises(RuleFileError, match="读不到"):
        r.load_hl_calc(tmp_path / "nope.json")


@pytest.mark.parametrize(
    ("name", "path", "value", "message"),
    [
        ("hl_universe_v1.json", "event.debounce_s", 9, "debounce_s"),
        ("hl_universe_v1.json", "retention_days.fills", 20, "fills"),
        ("hl_universe_v1.json", "retention_days.fills_mm_detail", 6.5, "short_window_days"),
        ("hl_universe_v1.json", "retention_days.fills_mm_detail", 36, "fills_mm_detail"),
        ("hl_universe_v1.json", "retention_days.tracked_trades", 2, "tracked_trades"),
        ("hl_universe_v1.json", "retention_days.tracked_trades", 7, "最长的视图"),
    ],
)
def test_cross_file_constraints(
    tmp_path: Path, name: str, path: str, value: Any, message: str
) -> None:
    (tmp_path / name).write_text(_patched(name, path, value), encoding="utf-8")
    with pytest.raises(RuleFileError, match=message):
        r.load_chain_rules(tmp_path)


def test_rules_are_frozen() -> None:
    with pytest.raises(ValueError, match="frozen"):
        BUNDLE.cex.rule_version = "x"  # type: ignore[misc]
