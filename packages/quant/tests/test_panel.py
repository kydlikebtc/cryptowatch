"""面板：逐因子取值、标准化接线、隔离与防未来函数。"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import pytest

from quant.asof import AsOf, LookaheadError
from quant.factors import panel
from quant.factors.panel import NoBaseline, build_row
from quant.factors.params import Params
from quant.factors.spec import (
    BaselineSample,
    FactorFn,
    FactorSet,
    NormSpec,
    RawResult,
    load_factor_set,
    parse_factor_set,
)
from quant.norm import NormResult
from quant.rules import read_rules
from quant.series import DAY_MS, HOUR_MS

from .fakes import FakeReader

T = 1_000 * 4 * HOUR_MS


def _view(t_ms: int = T) -> AsOf:
    return AsOf(FakeReader(), t_ms, strict=True)


def _set(*ids: str, **changes: Any) -> FactorSet:
    items = [{**f, **changes} for f in read_rules("factors_v1.json")["factors"] if f["id"] in ids]
    return parse_factor_set({"factor_set_version": "t", "factors": items})


def _always(result: RawResult) -> FactorFn:
    def fn(reader: AsOf, t_ms: int, params: Params, /) -> RawResult:
        return result

    return fn


def test_every_factor_is_present_and_unimplemented_ones_say_disabled() -> None:
    factors = load_factor_set()
    row = build_row(_view(), T, factors, NoBaseline(), lookup=lambda name: None)
    assert tuple(v.factor_id for v in row.values) == factors.ids
    assert {v.reason for v in row.values} == {"disabled"}
    assert all(v.raw is None and v.norm is None and v.coverage is None for v in row.values)
    assert (row.symbol, row.official, row.factor_set_version) == ("BTC", True, "factors-v1")
    assert not build_row(_view(T + HOUR_MS), T + HOUR_MS, factors, NoBaseline(),
                         lookup=lambda name: None).official  # fmt: skip


def test_raw_values_are_normalized_against_the_official_baseline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, int, int, int]] = []
    history = (BaselineSample(T - DAY_MS, 1.0, "seed"),)

    class Source:
        def samples(
            self, factor_id: str, version: int, start_ms: int, end_ms: int
        ) -> Sequence[BaselineSample]:
            calls.append((factor_id, version, start_ms, end_ms))
            return history

    def fake(
        raw: float, ts_ms: int, spec: NormSpec, samples: Sequence[BaselineSample]
    ) -> NormResult:
        assert (raw, ts_ms) == (0.6, T)
        return NormResult(0.25, len(samples), 1.0 if samples else 0.0, None)

    monkeypatch.setattr(panel, "normalize", fake)
    fn = _always(RawResult.ok(0.6, coverage=0.95, as_of_ms=T))
    row = build_row(_view(), T, _set("F_taker_ratio_4h", "F_zperp_24h"), Source(),
                    lookup=lambda name: fn)  # fmt: skip
    pctile, given = row.get("F_taker_ratio_4h"), row.get("F_zperp_24h")
    assert pctile is not None
    assert given is not None
    assert (pctile.norm, pctile.baseline_n, pctile.seed_share, pctile.coverage) == (
        0.25,
        1,
        1,
        0.95,
    )
    assert given.baseline_n == 0
    assert row.get("没有") is None
    # 只有用基线的方法才去取历史，窗口是 (t − window_d, t)。
    assert calls == [("F_taker_ratio_4h", 1, T - 90 * DAY_MS, T)]


def test_missing_raw_and_categories_skip_normalization(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*args: object) -> NormResult:
        raise AssertionError("不该走到标准化")

    monkeypatch.setattr(panel, "normalize", boom)
    fns = {
        "flow_booster": _always(RawResult.missing("low_coverage", coverage=0.5, as_of_ms=T)),
        "value_area_pos": _always(RawResult.category("above", coverage=1.0, as_of_ms=T)),
    }
    row = build_row(_view(), T, _set("F_zperp_24h", "S_va_pos"), NoBaseline(), lookup=fns.get)
    numeric, category = row.values
    assert (numeric.raw, numeric.reason, numeric.coverage) == (None, "low_coverage", 0.5)
    assert (category.cat, category.norm, category.reason) == ("above", None, None)


def test_disabled_factors_are_not_even_called() -> None:
    def boom(reader: AsOf, t_ms: int, params: Params, /) -> RawResult:
        raise AssertionError("停用的因子不该被调用")

    row = build_row(_view(), T, _set("F_zperp_24h", enabled=False), NoBaseline(),
                    lookup=lambda name: boom)  # fmt: skip
    assert row.values[0].reason == "disabled"


@pytest.mark.parametrize(
    ("factor_id", "result", "error"),
    [
        ("F_zperp_24h", RawResult.ok(1.0, coverage=1.0, as_of_ms=T + 1), LookaheadError),
        ("S_va_pos", RawResult.category("sideways", coverage=1.0, as_of_ms=T), ValueError),
        ("S_va_pos", RawResult.ok(1.0, coverage=1.0, as_of_ms=T), ValueError),
    ],
)
def test_functions_that_break_the_contract_fail_loudly(
    factor_id: str, result: RawResult, error: type[Exception]
) -> None:
    with pytest.raises(error):
        build_row(_view(), T, _set(factor_id), NoBaseline(), lookup=lambda name: _always(result))


def test_reading_past_t_is_blocked_inside_a_factor() -> None:
    def peek(reader: AsOf, t_ms: int, params: Params, /) -> RawResult:
        reader.points("dvol", t_ms, t_ms + 1)
        raise AssertionError("到不了这里")

    with pytest.raises(LookaheadError):
        build_row(_view(), T, _set("F_zperp_24h"), NoBaseline(), lookup=lambda name: peek)


def test_grid_and_reader_must_agree() -> None:
    factors = _set("F_zperp_24h")
    with pytest.raises(ValueError, match="整点"):
        build_row(_view(T + 1), T + 1, factors, NoBaseline())
    with pytest.raises(ValueError, match="截止时刻"):
        build_row(_view(T + HOUR_MS), T, factors, NoBaseline())


def test_same_input_gives_the_same_row_and_no_baseline_is_empty() -> None:
    factors = load_factor_set()
    assert NoBaseline().samples("F_zperp_24h", 1, 0, T) == ()
    rows = [build_row(_view(), T, factors, NoBaseline(), lookup=lambda n: None) for _ in range(2)]
    assert rows[0] == rows[1]
