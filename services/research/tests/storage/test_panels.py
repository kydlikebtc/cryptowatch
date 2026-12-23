"""面板仓储与标准化基线。"""

import dataclasses

import pytest

from quant.factors.panel import PanelRow
from quant.factors.spec import BaselineSample, FactorValue
from quant.series import HOUR_MS, OFFICIAL_STEP_MS, is_official
from research.errors import StorageError
from research.storage.engine import ResearchStore
from research.storage.panels import PanelBaseline, PanelMeta

T0 = 1_609_459_200_000
META = PanelMeta("p1", "BTC", "seed", "factors-v1", "hash", T0, T0, 5)


def value(factor_id: str, ts_ms: int, raw: float | None, *, version: int = 1) -> FactorValue:
    return FactorValue(
        factor_id=factor_id, version=version, ts_ms=ts_ms, official=is_official(ts_ms), raw=raw,
        cat=None, norm=None if raw is None else 0.5, coverage=None if raw is None else 1.0,
        baseline_n=0 if raw is None else 90, seed_share=0.25 if raw is not None else 0.0,
        reason="no_data" if raw is None else None, as_of_ms=None if raw is None else ts_ms,
    )  # fmt: skip


def row(ts_ms: int, *values: FactorValue) -> PanelRow:
    return PanelRow("BTC", ts_ms, is_official(ts_ms), "factors-v1", values)


def test_meta_round_trip_and_update(store: ResearchStore) -> None:
    assert store.panels.meta("p1") is None
    store.panels.save_meta(META)
    store.panels.save_meta(dataclasses.replace(META, to_ms=T0 + 1, built_ms=6))
    assert store.panels.meta("p1") == dataclasses.replace(META, to_ms=T0 + 1, built_ms=6)


@pytest.mark.parametrize(
    "change",
    [{"data_hash": "other"}, {"factor_set_version": "v2"}, {"symbol": "ETH"}, {"origin": "live"}],
)
def test_same_panel_id_with_different_data_is_refused(
    store: ResearchStore, change: dict[str, str]
) -> None:
    store.panels.save_meta(META)
    with pytest.raises(StorageError, match="p1"):
        store.panels.save_meta(dataclasses.replace(META, **change))  # type: ignore[arg-type]
    assert store.panels.meta("p1") == META


def test_rows_round_trip_sorted_and_overwrite(store: ResearchStore) -> None:
    store.panels.save_meta(META)
    later = row(T0 + OFFICIAL_STEP_MS, value("V_b", T0 + OFFICIAL_STEP_MS, 2.0))
    first = row(T0, value("V_b", T0, None), value("F_a", T0, 1.0))
    assert store.panels.save_rows("p1", [later, first]) == 3
    assert store.panels.save_rows("p1", [row(T0, value("F_a", T0, 9.0))]) == 1
    got = store.panels.rows("p1", T0, T0 + OFFICIAL_STEP_MS)
    assert [r.ts_ms for r in got] == [T0, T0 + OFFICIAL_STEP_MS]
    assert [v.factor_id for v in got[0].values] == ["F_a", "V_b"]
    assert got[0].get("F_a") == value("F_a", T0, 9.0)
    assert got[0].get("V_b") == value("V_b", T0, None)
    assert (got[0].symbol, got[0].official, got[0].factor_set_version) == (
        "BTC", True, "factors-v1",
    )  # fmt: skip
    assert store.panels.rows("p1", T0 + 1, T0 + 2) == ()


def test_factor_reads_one_column_including_missing_cells(store: ResearchStore) -> None:
    store.panels.save_meta(META)
    cells = [value("F_a", T0 + i * HOUR_MS, None if i == 1 else float(i)) for i in range(3)]
    store.panels.save_rows("p1", [row(c.ts_ms, c) for c in cells])
    assert store.panels.factor("p1", "F_a", T0, T0 + HOUR_MS) == tuple(cells[:2])
    assert store.panels.factor("p1", "F_x", T0, T0 + HOUR_MS) == ()


def test_unknown_panel_is_an_error(store: ResearchStore) -> None:
    with pytest.raises(StorageError, match="p1"):
        store.panels.save_rows("p1", [row(T0, value("F_a", T0, 1.0))])
    with pytest.raises(StorageError, match="p1"):
        store.panels.rows("p1", 0, T0)


def test_rows_must_belong_to_the_panel(store: ResearchStore) -> None:
    store.panels.save_meta(META)
    wrong = dataclasses.replace(row(T0, value("F_a", T0, 1.0)), symbol="ETH")
    with pytest.raises(StorageError, match="ETH"):
        store.panels.save_rows("p1", [wrong])


def test_baseline_returns_official_non_null_samples_of_one_version(store: ResearchStore) -> None:
    store.panels.save_meta(META)
    step = OFFICIAL_STEP_MS
    cells = [
        value("F_a", T0, 0.0),
        value("F_a", T0 + HOUR_MS, 1.0),
        value("F_a", T0 + step, 2.0),
        value("F_a", T0 + 2 * step, None),
        value("F_a", T0 + 3 * step, 3.0),
        value("F_a", T0 + 4 * step, 4.0),
        value("F_a", T0 + 5 * step, 5.0, version=2),
    ]
    store.panels.save_rows("p1", [row(c.ts_ms, c) for c in cells])
    samples = PanelBaseline(store.panels, "p1").samples("F_a", 1, T0, T0 + 4 * step)
    assert tuple(samples) == (
        BaselineSample(T0 + step, 2.0, "seed"),
        BaselineSample(T0 + 3 * step, 3.0, "seed"),
    ), "两端都不含；小时预览、空值、别的版本都不算"


def test_baseline_of_a_missing_panel_is_empty(store: ResearchStore) -> None:
    assert tuple(PanelBaseline(store.panels, "nope").samples("F_a", 1, 0, T0)) == ()
