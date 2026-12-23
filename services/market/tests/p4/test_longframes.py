"""长回放的输入：读导出目录、转换与聚合、按时刻切片。"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest

from market.calc._bars import aggregate_bars
from market.domain_p2 import BarAgg
from market.p4 import _exchange_io as io
from market.p4._exchange_io import ExchangeFileError, load_export
from market.p4._longframes import (
    Freshness,
    LongFrames,
    build_series,
    fold_bars,
    is_needed,
    needed_by,
)
from market.rules.structure_model import StructureRules
from market.runtime.tuning import Tuning
from quant.exchange import MANIFEST_FILE, ExchangeError, SeriesFile, data_hash, lines_checksum
from quant.series import DAY_MS, HOUR_MS, MINUTE_MS, Point

from .long_world import World, build_world, write_export

QUARTER = 15 * MINUTE_MS


@pytest.fixture(scope="module")
def world() -> World:
    return build_world(days=11)  # 含一个完整的自然周


def _all(_entry: SeriesFile) -> bool:
    return True


def _frames(directory: Path, world: World, rules: StructureRules) -> LongFrames:
    write_export(directory, world)
    needed = needed_by(rules)
    series = build_series(load_export(directory, lambda e: is_needed(e, needed)), rules)
    return LongFrames(series, rules, Freshness.of(Tuning()), None)


# ---------------------------------------------------------------- 读目录
def test_only_wanted_series_are_opened(
    world: World, structure_rules: StructureRules, tmp_path: Path
) -> None:
    write_export(tmp_path, world)
    (tmp_path / "points.funding_8h_pct.binance.jsonl").unlink()
    needed = needed_by(structure_rules)
    export = load_export(tmp_path, lambda entry: is_needed(entry, needed))
    assert set(export.points) == {"oi_base:bybit", "dvol"}
    assert ("binance", "perp", "15m") in export.bars
    with pytest.raises(ExchangeFileError, match="funding"):
        load_export(tmp_path, _all)


def test_directory_without_manifest_is_refused(world: World, tmp_path: Path) -> None:
    write_export(tmp_path, world)
    (tmp_path / MANIFEST_FILE).unlink()
    with pytest.raises(ExchangeFileError, match=MANIFEST_FILE):
        load_export(tmp_path, _all)


Mangle = Callable[[list[str]], list[str]]


@pytest.mark.parametrize(
    ("mangle", "reason"),
    [
        (lambda lines: lines[:-1], "校验"),
        (lambda lines: [lines[1], lines[0], *lines[2:]], "校验"),
        (lambda lines: [*lines, "[1"], "行"),
    ],
)
def test_tampered_files_are_refused(
    world: World, tmp_path: Path, mangle: Mangle, reason: str
) -> None:
    write_export(tmp_path, world)
    path = tmp_path / "bars.bybit.perp.1h.jsonl"
    lines = mangle(path.read_text(encoding="utf-8").splitlines())
    path.write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")
    with pytest.raises(ExchangeFileError, match=reason):
        load_export(tmp_path, _all)


def _rewrite(directory: Path, name: str, mangle: Mangle) -> None:
    """改内容并把清单一起改对：模拟「格式合法但数据本身不对」的导出。"""
    path = directory / name
    lines = mangle(path.read_text(encoding="utf-8").splitlines())
    path.write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")
    manifest = json.loads((directory / MANIFEST_FILE).read_text(encoding="utf-8"))
    for entry in manifest["series"]:
        if entry["file"] == name:
            entry.update(rows=len(lines), checksum=lines_checksum(lines))
    entries = [SeriesFile.model_validate(entry) for entry in manifest["series"]]
    manifest["data_hash"] = data_hash(entries)
    (directory / MANIFEST_FILE).write_text(json.dumps(manifest), encoding="utf-8")


def _shift_first(lines: list[str]) -> list[str]:
    first = json.loads(lines[0])
    return [json.dumps([first[0] + 1, *first[1:]]), *lines[1:]]


def _invert_first(lines: list[str]) -> list[str]:
    first = json.loads(lines[0])
    first[2], first[3] = first[3], first[2]
    return [json.dumps(first), *lines[1:]]


@pytest.mark.parametrize(
    ("name", "mangle", "reason"),
    [
        ("bars.bybit.perp.1h.jsonl", lambda lines: [lines[1], lines[0], *lines[2:]], "升序"),
        ("bars.bybit.perp.1h.jsonl", _shift_first, "对齐"),
        ("bars.bybit.perp.1h.jsonl", _invert_first, "不合理"),
        ("points.dvol.jsonl", lambda lines: [lines[1], lines[0], *lines[2:]], "升序"),
    ],
)
def test_wellformed_but_wrong_data_is_refused(
    world: World, tmp_path: Path, name: str, mangle: Mangle, reason: str
) -> None:
    write_export(tmp_path, world)
    _rewrite(tmp_path, name, mangle)
    with pytest.raises(ExchangeFileError, match=reason):
        load_export(tmp_path, _all)


def test_primary_series_is_required(
    world: World, structure_rules: StructureRules, tmp_path: Path
) -> None:
    write_export(tmp_path, world)
    export = load_export(tmp_path, lambda entry: entry.venue != "binance")
    with pytest.raises(ExchangeFileError, match="主序列"):
        build_series(export, structure_rules)


def test_failed_write_leaves_nothing(tmp_path: Path) -> None:
    def lines() -> list[str]:
        raise ExchangeError("坏了")

    with pytest.raises(ExchangeError):
        io.write_lines(tmp_path / "a.jsonl", (line for _ in range(1) for line in lines()))
    assert not list(tmp_path.iterdir())
    with pytest.raises(ExchangeFileError):
        io.write_lines(tmp_path / "missing" / "a.jsonl", ["x"])
    (tmp_path / "file").write_text("x", encoding="utf-8")
    with pytest.raises(ExchangeFileError):
        io.prepare_directory(tmp_path / "file")


# ---------------------------------------------------------------- 聚合
def _agg(world: World, timeframe: str) -> tuple[BarAgg, ...]:
    minutes = world.minutes["binance", "perp"]
    return aggregate_bars(minutes, timeframe, until_ms=world.end_ms, min_coverage=0.9)  # type: ignore[arg-type]


@pytest.mark.parametrize("timeframe", ["4h", "1d", "1w"])
def test_folding_hours_equals_folding_minutes(world: World, timeframe: str) -> None:
    folded = [b for b in fold_bars(_agg(world, "1h"), timeframe, 0.9)  # type: ignore[arg-type]
              if b.close_ms <= world.end_ms]  # fmt: skip
    direct = _agg(world, timeframe)
    assert len(folded) == len(direct) > 0
    for mine, theirs in zip(folded, direct, strict=True):
        assert mine.vol_base == pytest.approx(theirs.vol_base, rel=1e-12)
        assert mine.net_base == pytest.approx(theirs.net_base, abs=1e-6)
        same = replace(mine, vol_base=theirs.vol_base, buy_base=theirs.buy_base,
                       sell_base=theirs.sell_base)  # fmt: skip
        assert same == theirs


def test_incomplete_buckets_follow_the_coverage_rule(world: World) -> None:
    hours = _agg(world, "1h")
    holes = tuple(b for i, b in enumerate(hours) if i != 5)
    four = fold_bars(holes, "4h", 0.9)
    assert hours[4].open_ms not in {b.open_ms for b in four}, "四根缺一根：覆盖 75%，不产出"
    days = fold_bars(holes, "1d", 0.9)
    assert days[0].minutes == 23 * 60, "一天缺一小时：覆盖 96%，照常产出并记下分钟数"


def test_missing_flow_in_one_bar_voids_the_bucket(world: World) -> None:
    hours = list(_agg(world, "1h"))
    hours[1] = replace(hours[1], buy_base=None, sell_base=None)
    assert fold_bars(hours, "4h", 0.9)[0].net_base is None


def test_hours_fall_back_to_quarters(
    world: World, structure_rules: StructureRules, tmp_path: Path
) -> None:
    write_export(tmp_path, world)
    export = load_export(tmp_path, lambda e: e.venue == "binance" and e.tf == "15m")
    series = build_series(export, structure_rules)
    assert len(series.bars["binance", "perp", "1h"]) == 11 * 24
    assert series.oi == {}


# ---------------------------------------------------------------- 按时刻切片
def test_frame_only_shows_what_was_available(
    world: World, structure_rules: StructureRules, tmp_path: Path
) -> None:
    frames = _frames(tmp_path, world, structure_rules)
    t_ms = world.first_ms + 10 * DAY_MS + 3 * HOUR_MS + QUARTER
    frame = frames.frame(t_ms)
    for timeframe in ("15m", "1h", "4h", "1d", "1w"):
        bars = frame.bars("binance", "perp", timeframe)
        last, length = bars[-1].close_ms, bars[-1].close_ms - bars[-1].open_ms
        assert last <= t_ms < last + length
    assert frame.price == frame.bars("binance", "perp", "15m")[-1].close
    assert frame.oi("bybit")[-1].ts_ms == t_ms - QUARTER
    assert frame.oi("okx") == ()
    assert frame.dvol is not None
    assert frame.dvol.ts_ms == t_ms - QUARTER
    assert frame.profile_bars(0) == ()
    assert frame.bars("coinbase", "spot", "1h") == ()


def test_stale_price_and_dvol_are_missing_not_carried(
    world: World, structure_rules: StructureRules, tmp_path: Path
) -> None:
    frames = _frames(tmp_path, world, structure_rules)
    assert frames.frame(world.end_ms + 5 * MINUTE_MS).price is not None
    assert frames.frame(world.end_ms + 6 * MINUTE_MS).price is None
    assert frames.frame(world.end_ms + 25 * HOUR_MS).dvol is not None
    assert frames.frame(world.end_ms + 26 * HOUR_MS).dvol is None


def test_nothing_before_the_first_close(
    world: World, structure_rules: StructureRules, tmp_path: Path
) -> None:
    frame = _frames(tmp_path, world, structure_rules).frame(world.first_ms)
    assert frame.price is None
    assert frame.bars("binance", "perp", "15m") == ()
    assert frame.oi("bybit") == (), "与第一根 K 线同时的 OI 点没有现价可折算，丢掉"


def test_oi_before_the_first_bar_is_dropped(
    world: World, structure_rules: StructureRules, tmp_path: Path
) -> None:
    early = Point(world.first_ms - HOUR_MS, world.first_ms - HOUR_MS, 1.0, None)
    write_export(tmp_path, replace(world, oi={"bybit": (early, *world.oi["bybit"])}))
    snaps = build_series(load_export(tmp_path, _all), structure_rules).oi["bybit"]
    assert snaps[0].ts_ms == world.first_ms + HOUR_MS
    assert snaps[0].oi_usd == pytest.approx(snaps[0].oi_base * 90_000, rel=0.05)
