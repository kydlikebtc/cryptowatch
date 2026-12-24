"""`chain_ladder`：对拍契约样例，以及各类别的取舍、缺块、窗口与校准状态。"""

from __future__ import annotations

import logging
from typing import Any, Final

import pytest

from chain.calc.ladder import build_chain_ladder
from chain.rules import ChainLadderRules
from chain.testing import assert_no_full_address, default_rules
from contract import (
    CexPositionsBlock,
    HlPositionsBlock,
    LadderBlock,
    LadderItem,
    LiqEstBlock,
    LiqMapBin,
    SmartEvent,
)
from contract.samples import build_p3_envelopes
from contract.samples.data import GENERATED_MS

RULES: Final[ChainLadderRules] = default_rules().ladder
SAMPLES: Final[dict[str, Any]] = {e.block: e.payload for e in build_p3_envelopes()}
HL: Final[HlPositionsBlock] = SAMPLES["hl_positions"]
CEX: Final[CexPositionsBlock] = SAMPLES["cex_positions"]
LIQ: Final[LiqEstBlock] = SAMPLES["liq_est"]
SAMPLE: Final[LadderBlock] = SAMPLES["chain_ladder"]
HOUR_MS: Final = 3_600_000
PRICE: Final = 97_405.0


def _build(rules: ChainLadderRules = RULES, **overrides: Any) -> LadderBlock:
    args: dict[str, Any] = {
        "price": PRICE, "hl": HL, "cex": CEX, "liq_est": LIQ, "now_ms": GENERATED_MS, **overrides,
    }  # fmt: skip
    return build_chain_ladder(rules=rules, **args)


def _of(block: LadderBlock, cat: str) -> list[LadderItem]:
    return [i for i in (*block.upcoming, *block.past) if i.cat == cat]


def _priorities(**changes: Any) -> ChainLadderRules:
    return RULES.model_copy(update={"priority": RULES.priority.model_copy(update=changes)})


def _entries_only(hl: HlPositionsBlock) -> HlPositionsBlock:
    """只留开仓与反手：契约样例的梯度条目是按这两种动作写的。"""
    kept = tuple(e for e in hl.smart_events if e.action in ("open", "flip"))
    return hl.model_copy(update={"smart_events": kept})


def test_reproduces_the_contract_sample_item_by_item() -> None:
    built = _build(hl=_entries_only(HL))
    for got, want in zip(built.upcoming, SAMPLE.upcoming, strict=True):
        assert got == want
    for got, want in zip(built.past, SAMPLE.past, strict=True):
        assert got == want
    assert built == SAMPLE


def test_block_parameters_come_from_the_rules() -> None:
    built = _build()
    assert (built.price, built.bucket_usd, built.view_pct) == (PRICE, 50, 15)
    assert [(c.id, c.side) for c in built.categories] == [(c.id, c.side) for c in RULES.categories]


@pytest.mark.parametrize(
    ("missing", "gone"),
    [
        ("hl", {"hl_liq", "hl_cost", "hl_liq_past", "hl_smart"}),
        ("cex", {"cex_batch"}),
        ("liq_est", {"liq_est", "liq_est_swept"}),
    ],
)
def test_a_missing_source_only_removes_its_own_categories(missing: str, gone: set[str]) -> None:
    sources: dict[str, Any] = {missing: None}
    built = _build(RULES, **sources)
    left = {i.cat for i in (*built.upcoming, *built.past)}
    assert left == {c.id for c in RULES.categories} - gone
    assert len(built.categories) == len(RULES.categories)


def test_all_sources_missing_is_an_empty_but_valid_block() -> None:
    built = _build(price=None, hl=None, cex=None, liq_est=None)
    assert (built.price, built.upcoming, built.past) == (None, (), ())


def test_without_a_price_sides_are_neutral_and_hl_levels_are_left_out() -> None:
    built = _build(price=None)
    assert {i.side for i in (*built.upcoming, *built.past)} == {"neutral"}
    assert _of(built, "hl_liq") == _of(built, "hl_cost") == []
    assert _of(built, "liq_est")


def test_census_block_has_no_levels_but_keeps_events() -> None:
    coverage = HL.coverage.model_copy(update={"pct": 12.0, "state": "census"})
    census = HL.model_copy(
        update={
            "coverage": coverage, "liq_map": None, "quadrants": None, "net_upnl_pct": None,
            "cost_bands": None,
        }
    )  # fmt: skip
    built = _build(hl=census)
    assert _of(built, "hl_liq") == _of(built, "hl_cost") == []
    assert _of(built, "hl_smart")
    assert _of(built, "hl_liq_past")


# ---------- hl_liq / hl_cost ----------


def _liq_map(*bins: tuple[float, float, float]) -> HlPositionsBlock:
    assert HL.liq_map is not None
    rows = tuple(
        LiqMapBin(px=px, long_usd_m=long_m, short_usd_m=short_m, n=1)
        for px, long_m, short_m in bins
    )
    return HL.model_copy(update={"liq_map": HL.liq_map.model_copy(update={"bins": rows})})


def test_hl_liq_takes_the_heaviest_per_side_and_never_the_empty_side() -> None:
    built = _build(
        _priorities(hl_liq=(80, 60)),
        hl=_liq_map((90_000, 5, 0), (91_000, 9, 0), (92_000, 7, 0), (97_250, 1, 3), (99_000, 0, 2)),
    )
    rows = [(i.price, i.priority, i.strength, i.amount_m, i.label) for i in _of(built, "hl_liq")]
    assert rows == [
        (99_125, 60, "med", 2, "HL 空头清算位"),
        (97_452.5, 80, "high", 3, "HL 空头清算位"),  # 现价 97,405 在这一档里、已过中点
        (92_125, 60, "med", 7, "HL 多头清算位"),
        (91_125, 80, "high", 9, "HL 多头清算位"),
    ]


def test_hl_liq_inside_the_price_bin_stays_on_its_own_side() -> None:
    """现价落在档内：空头清算位一定在上方当阻力，多头清算位一定在下方当支撑。"""
    built = _build(price=98_100.0, hl=_liq_map((98_000, 6, 40)))
    rows = {i.label: (i.price, i.side) for i in _of(built, "hl_liq")}
    assert rows == {
        "HL 空头清算位": (98_125, "resistance"),
        "HL 多头清算位": (98_050, "support"),
    }


def test_hl_cost_splits_by_midpoint() -> None:
    items = _of(_build(price=97_500.0), "hl_cost")
    at_price = next(i for i in items if i.price == 97_500.0)
    assert at_price.side == "neutral"
    # 中点等于现价的带归下侧，按名义额仍排第一。
    assert at_price.priority == RULES.priority.hl_cost[0]
    assert sum(1 for i in items if i.price > 97_500) == 3
    assert sum(1 for i in items if i.price <= 97_500) == 3


# ---------- liq_est ----------


def _calibrated(status: str, amount: float | None) -> LiqEstBlock:
    short, major = LIQ.profiles
    bands = tuple(b.model_copy(update={"amount_m": amount}) for b in short.bands)
    swept = tuple(s.model_copy(update={"model_usd_m": amount}) for s in LIQ.swept)
    calibration = LIQ.calibration.model_copy(update={"status": status})
    return LIQ.model_copy(
        update={
            "calibration": calibration, "swept": swept,
            "profiles": (short.model_copy(update={"bands": bands}), major),
        }
    )  # fmt: skip


def test_uncalibrated_items_have_no_dollar_estimate_anywhere() -> None:
    built = _build()
    estimates = [*_of(built, "liq_est"), *_of(built, "liq_est_swept")]
    assert all(i.amount_m is None for i in estimates)
    for item in estimates:
        texts = [item.label, item.detail, *(v for k, v in item.kv if k != "实际强平额")]
        assert not any("$" in text for text in texts), texts
        assert "模型" in item.label
        assert ("校准状态", "未校准") in item.kv or ("模型预计额", "未校准") in item.kv


def test_calibrated_items_show_amounts() -> None:
    built = _build(liq_est=_calibrated("calibrated", 12.3))
    band = next(i for i in _of(built, "liq_est") if i.label.startswith("短线带"))
    assert band.amount_m == 12.3
    assert dict(band.kv)["校准状态"] == "已校准"
    swept = _of(built, "liq_est_swept")[0]
    assert (swept.amount_m, dict(swept.kv)["模型预计额"]) == (12.3, "$12.3M")


def test_stale_calibration_is_treated_as_uncalibrated() -> None:
    built = _build(liq_est=_calibrated("stale", None))
    assert dict(_of(built, "liq_est")[0].kv)["校准状态"] == "校准已过期，按未校准对待"
    assert dict(_of(built, "liq_est_swept")[0].kv)["模型预计额"] == "未校准"


def test_priority_is_clamped_to_100() -> None:
    high = {p: {"high": 99, "med": 98} for p in ("short", "major")}
    built = _build(_priorities(liq_est=high, liq_est_resonance_bonus=4))
    assert max(i.priority for i in _of(built, "liq_est")) == 100


# ---------- 已发生 ----------


def test_past_window_is_applied_to_every_past_category() -> None:
    kept = RULES.past_window_h * HOUR_MS
    for cat in ("hl_liq_past", "hl_smart", "liq_est_swept", "cex_batch"):
        newest = max(i.time_ms or 0 for i in _of(_build(), cat))
        edge = _of(_build(now_ms=newest + kept), cat)
        assert [i.time_ms for i in edge] == [newest] * len(edge)
        assert edge, cat
        assert _of(_build(now_ms=newest + kept + 1), cat) == []


def test_smart_lists_every_kind_of_move() -> None:
    items = _of(_build(), "hl_smart")
    assert len(items) == len(HL.smart_events)
    assert {i.detail.split()[0] for i in items} == {"开仓", "加仓", "减仓", "平仓", "反手"}


@pytest.mark.parametrize(
    ("action", "side", "word", "direction"),
    [
        ("open", "long", "做多", 1), ("open", "short", "做空", -1),
        ("add", "long", "做多", 1), ("add", "short", "做空", -1),
        ("flip", "long", "做多", 1), ("flip", "short", "做空", -1),
        ("reduce", "long", "减多", -1), ("reduce", "short", "减空", 1),
        ("close", "long", "平多", -1), ("close", "short", "平空", 1),
    ],
)  # fmt: skip
def test_smart_direction_is_the_side_that_traded(
    action: str, side: str, word: str, direction: int
) -> None:
    """平多、减多是卖出，归空方；平空、减空是买入，归多方。"""
    base: SmartEvent = next(e for e in HL.smart_events if e.action == "flip")
    event = base.model_copy(update={"action": action, "side": side, "tag": "weak"})
    (item,) = _of(_build(hl=HL.model_copy(update={"smart_events": (event,)})), "hl_smart")
    assert (item.label.endswith(word), item.dir) == (True, direction)
    assert item.amount_m == event.delta_usd_m


@pytest.mark.parametrize(
    ("tag", "is_whale", "label", "priority"),
    [
        ("smart", True, "常盈利鲸做多", 74), ("weak", False, "常亏损做多", 56),
        ("mm", True, "做市类鲸做多", 52), ("neutral", True, "中性鲸做多", 58),
        (None, True, "画像中鲸做多", 58),
    ],
)  # fmt: skip
def test_smart_label_and_priority_by_tag(
    tag: str | None, is_whale: bool, label: str, priority: int
) -> None:
    base: SmartEvent = next(e for e in HL.smart_events if e.action == "flip")
    event = base.model_copy(update={"tag": tag, "is_whale": is_whale, "side": "long"})
    (item,) = _of(_build(hl=HL.model_copy(update={"smart_events": (event,)})), "hl_smart")
    assert (item.label, item.priority, item.dir) == (label, priority, 1)


def test_finished_batches_are_left_out() -> None:
    shown = {i.price for i in _of(_build(), "cex_batch")}
    in_place = {
        i.cost_mid for v in CEX.batches for i in v.items if i.status not in ("cleared", "expired")
    }
    assert shown == in_place
    first = CEX.batches[0]
    expired = tuple(i.model_copy(update={"status": "expired"}) for i in first.items)
    cex = CEX.model_copy(
        update={"batches": (first.model_copy(update={"items": expired}), *CEX.batches[1:])}
    )
    assert not any(i.label.startswith("币安") for i in _of(_build(cex=cex), "cex_batch"))


def test_missing_figures_are_shown_as_dashes() -> None:
    liq = HL.liq_events[0].model_copy(update={"damage_pct": None})
    swept = LIQ.swept[0].model_copy(update={"actual_usd_m": None})
    built = _build(
        hl=HL.model_copy(update={"liq_events": (liq,)}),
        liq_est=LIQ.model_copy(update={"swept": (swept,)}),
    )
    assert dict(_of(built, "hl_liq_past")[0].kv)["伤害"] == "—"
    assert dict(_of(built, "liq_est_swept")[0].kv)["实际强平额"] == "—"


def test_full_coverage_sweep_amount_is_not_marked_as_a_floor() -> None:
    swept = LIQ.swept[0].model_copy(update={"actual_usd_m": 3.0, "actual_lower_bound": False})
    built = _build(liq_est=LIQ.model_copy(update={"swept": (swept,)}))
    assert dict(_of(built, "liq_est_swept")[0].kv)["实际强平额"] == "$3.0M"


def test_ordering_and_purity() -> None:
    built = _build()
    up = [(-i.price, -i.priority, i.cat, i.label) for i in built.upcoming]
    past = [(-i.price, -(i.time_ms or 0), i.cat, i.label) for i in built.past]
    assert (up, past) == (sorted(up), sorted(past))
    assert all(i.time_ms is None and i.dir is None for i in built.upcoming)
    assert _build().model_dump_json() == built.model_dump_json()


def test_no_full_address() -> None:
    assert_no_full_address(_build())


def test_logs_what_went_in_and_how_much_came_out(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO):
        built = _build(price=None, cex=None)
    (record,) = (r for r in caplog.records if r.getMessage() == "chain_ladder_built")
    ctx = vars(record)["ctx"]
    assert (ctx["price"], ctx["missing"]) == (None, ["cex"])
    assert (ctx["upcoming"], ctx["past"]) == (len(built.upcoming), len(built.past))
    assert ctx["outside_window"] == 0


@pytest.mark.parametrize(
    ("usd_m", "text"), [(999.9, "$999.9M"), (1_000.0, "$1.00B"), (1_324.0, "$1.32B")]
)
def test_amounts_switch_to_billions_at_one_thousand_millions(usd_m: float, text: str) -> None:
    event = HL.liq_events[0].model_copy(update={"ntl_usd_m": usd_m, "ts_ms": GENERATED_MS})
    (item,) = _of(_build(hl=HL.model_copy(update={"liq_events": (event,)})), "hl_liq_past")
    assert dict(item.kv)["名义额"] == text
