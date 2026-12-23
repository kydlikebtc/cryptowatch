"""研究库表结构：能建出来，并与 quant 里的类型逐字段对应；读取器满足 quant 的协议。"""

import dataclasses

from sqlalchemy import create_engine, inspect

from quant.exchange import PivotLine
from quant.factors.panel import BaselineSource
from quant.factors.spec import FactorValue
from quant.outcomes import OutcomeEvent
from quant.series import Bar, Point, SeriesReader
from research.collectors.base import BarSeries, PointSeries
from research.reader import ResearchReader
from research.storage.models import (
    BarRow,
    Base,
    EventRow,
    PanelMetaRow,
    PanelValueRow,
    PivotRow,
    PointRow,
    RunRow,
)
from research.storage.panels import PanelBaseline, PanelMeta, PanelRepo
from research.storage.runs import RunRecord
from research.storage.series import SeriesRepo

TABLES = {
    "r_bars", "r_points", "r_backfill_cursor", "r_panel", "r_panel_meta", "r_events", "r_pivots",
    "r_runs",
}  # fmt: skip


def _fields(cls: type) -> set[str]:
    return {f.name for f in dataclasses.fields(cls)}


def _columns(row: type[Base]) -> set[str]:
    return {column.name for column in row.__table__.columns}


def test_all_tables_can_be_created() -> None:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    assert set(inspect(engine).get_table_names()) == TABLES
    engine.dispose()


def test_columns_match_the_types_they_store() -> None:
    assert _columns(PanelValueRow) == (_fields(FactorValue) - {"official"}) | {"panel_id"}
    assert _columns(PanelMetaRow) == _fields(PanelMeta)
    assert _columns(EventRow) == _fields(OutcomeEvent)
    assert _columns(PivotRow) == _fields(PivotLine)
    assert _columns(RunRow) == _fields(RunRecord)
    assert _columns(PointRow) == _fields(Point) | {"metric", "symbol"}
    bar_only = _fields(Bar) - {"close_ms", "coverage"}
    assert _columns(BarRow) == bar_only | {"venue", "market", "symbol", "tf"}


def test_reader_and_baseline_satisfy_the_quant_protocols() -> None:
    engine = create_engine("sqlite://")
    reader: SeriesReader = ResearchReader(SeriesRepo(engine), "BTC")
    baseline: BaselineSource = PanelBaseline(PanelRepo(engine), "p")
    assert reader.symbol == "BTC"
    assert callable(baseline.samples)
    engine.dispose()


def test_series_keys_are_stable() -> None:
    assert BarSeries("binance", "perp", "1h").key == "bars:binance:perp:1h"
    assert PointSeries("funding_8h_pct:bybit").key == "points:funding_8h_pct:bybit"
