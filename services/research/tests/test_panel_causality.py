"""面板的防未来函数断言（P4 规格 4.6），以及「故意作弊的因子会被抓住」的反证。"""

from __future__ import annotations

import itertools
import random

import pytest

from quant.asof import AsOf, LookaheadError
from quant.factors import declare
from quant.factors.panel import NoBaseline, PanelRow
from quant.factors.params import Params
from quant.factors.spec import FactorFn, FactorSet, FactorSpec, NormSpec, RawResult, load_factor_set
from quant.series import DAY_MS, HOUR_MS, SeriesReader
from research._panel_cache import BufferedReader
from research.panel import build_panel
from research.reader import ResearchReader
from research.storage.engine import open_store

from .panel_assertions import (
    Build,
    Truncated,
    assert_deterministic,
    assert_poison_proof,
    assert_prefix_invariant,
)
from .panel_world import STEP, T0, build_world

DAYS = 100
FROM = T0 + 70 * DAY_MS
CUT = T0 + 92 * DAY_MS
END = T0 + 96 * DAY_MS


@pytest.fixture(scope="module")
def reader() -> SeriesReader:
    """整份合成历史的读取器；数据比 `END` 多几天，作弊的因子有未来可偷看。"""
    store = open_store("sqlite://")
    build_world(DAYS).save(store)
    return BufferedReader(ResearchReader(store.series, "BTC"))


def _builder(factors: FactorSet, from_ms: int = FROM) -> Build:
    def build(source: SeriesReader, to_ms: int) -> tuple[PanelRow, ...]:
        return tuple(build_panel(source, factors, NoBaseline(), from_ms, to_ms))

    return build


REAL = _builder(load_factor_set())


def test_real_factors_pass_all_assertions(reader: SeriesReader) -> None:
    assert_deterministic(REAL, reader, CUT)
    assert_prefix_invariant(REAL, reader, CUT, END)
    assert_poison_proof(REAL, reader, CUT)


def test_the_assertions_cover_real_values_not_just_gaps(reader: SeriesReader) -> None:
    """断言要有意义，前提是大多数有长历史的因子真的算出了数、标准化也真的用上了基线。"""
    last = REAL(reader, CUT)[-1]
    factors = load_factor_set().by_id()
    present = {v.factor_id for v in last.values if v.raw is not None or v.cat is not None}
    missing = {f.id for f in factors.values() if f.history_class == "A" and f.id not in present}
    assert missing <= {"S_ma55_dist"} | {"E_onchain_cdd"}, missing
    based = [v for v in last.values if v.norm is not None and v.baseline_n > 0]
    assert len(based) >= 3
    assert all(v.seed_share == 1 for v in based)


# ---------------------------------------------------------------- 作弊的因子

CHEAT = "test_cheat"


def _spec(norm: NormSpec) -> FactorSpec:
    return FactorSpec(
        id="F_cheat", family="F", version=1, label="作弊", fn=CHEAT, params=Params({}), norm=norm,
        history_class="A", prior_sign=1, seedable=True, enabled=True, raw_unit="z",
    )  # fmt: skip


def _cheating(monkeypatch: pytest.MonkeyPatch, fn: FactorFn) -> Build:
    entry = declare.Declared(name=CHEAT, module=__name__, fn=fn, ready=True)
    monkeypatch.setitem(declare._TABLE, CHEAT, entry)
    factors = FactorSet(
        factor_set_version="cheat", factors=(_spec(NormSpec(method="linear_clip", scale=3.0)),)
    )
    return _builder(factors, CUT - 2 * DAY_MS)


def _tomorrow(source: SeriesReader, t_ms: int) -> float | None:
    """t 之后 24 小时的收益（这就是标签），没有数据为 None。"""
    bars = source.bars("binance", "perp", "1h", t_ms - HOUR_MS, t_ms + DAY_MS)
    return (bars[-1].close / bars[0].close - 1) * 100 if bars else None


def reads_past_the_cutoff(reader: AsOf, t_ms: int, params: Params, /) -> RawResult:
    """直接向读取器要未来的数据。"""
    ret = _tomorrow(reader, t_ms)
    if ret is None:
        return RawResult.missing("no_data")
    return RawResult.ok(ret, coverage=1, as_of_ms=t_ms)


def goes_around_the_guard(reader: AsOf, t_ms: int, params: Params, /) -> RawResult:
    """绕开截止时刻，直接拿底层读取器，还谎报可得时刻。"""
    ret = _tomorrow(reader._reader, t_ms)
    if ret is None:
        return RawResult.missing("no_data")
    return RawResult.ok(ret, coverage=1, as_of_ms=t_ms)


def admits_future_input(reader: AsOf, t_ms: int, params: Params, /) -> RawResult:
    """返回值里承认用到了 t 之后的输入。"""
    return RawResult.ok(1.0, coverage=1, as_of_ms=t_ms + 1)


@pytest.mark.parametrize("fn", [reads_past_the_cutoff, admits_future_input])
def test_reading_the_future_fails_at_once(
    monkeypatch: pytest.MonkeyPatch, reader: SeriesReader, fn: FactorFn
) -> None:
    with pytest.raises(LookaheadError):
        _cheating(monkeypatch, fn)(reader, CUT)


def test_bypassing_the_guard_is_caught_by_truncation_and_poison(
    monkeypatch: pytest.MonkeyPatch, reader: SeriesReader
) -> None:
    build = _cheating(monkeypatch, goes_around_the_guard)
    assert len(build(reader, CUT)) == 13, "作弊的因子本身算得出数，光看结果发现不了"
    assert_deterministic(build, reader, CUT)
    with pytest.raises(AssertionError, match="F_cheat"):
        assert_prefix_invariant(build, reader, CUT, END)
    with pytest.raises(AssertionError, match="投毒后变了"):
        assert_poison_proof(build, reader, CUT)


def test_hidden_state_is_caught_by_the_determinism_assertion(
    monkeypatch: pytest.MonkeyPatch, reader: SeriesReader
) -> None:
    counter = itertools.count()

    def remembers(reader: AsOf, t_ms: int, params: Params, /) -> RawResult:
        return RawResult.ok(float(next(counter)), coverage=1, as_of_ms=t_ms)

    with pytest.raises(AssertionError, match="两次运行不同"):
        assert_deterministic(_cheating(monkeypatch, remembers), reader, CUT)


def test_a_different_number_of_cells_is_a_difference(reader: SeriesReader) -> None:
    rng = random.Random(1)  # noqa: S311
    lengths = iter([CUT, CUT - STEP])
    with pytest.raises(AssertionError, match="格数不同"):
        assert_deterministic(lambda r, _to: REAL(r, next(lengths)), reader, CUT)
    assert Truncated(reader, CUT).symbol == "BTC"
    assert rng.random() < 1
