"""回灌标准化基线：只收可回灌的正式格、绝不动线上算过的格、对不上就整个文件不收。"""

from __future__ import annotations

import json
import logging
import random
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

import pytest

from common.clock import FixedClock
from market.p4 import _baseline_import, cli
from market.p4._baseline_import import AUDIT_KEY, import_baseline
from market.p4._exchange_io import ExchangeFileError, write_lines, write_text
from market.p4.panel_job import PanelJob
from market.p4.storage import P4Store, open_p4_store
from market.storage.repo import MarketRepo, open_repo
from quant.exchange import (
    EXCHANGE_FORMAT,
    PanelFileMeta,
    PanelLine,
    dump_note,
    encode_panel_line,
    panel_meta_name,
)
from quant.factors.spec import FactorSpec, FactorValue, Origin
from quant.series import official_grid

from . import test_panel_job as panel
from .helpers import DAY, HOUR, SYMBOL, T0
from .scorer_rig import PANEL as FACTORS
from .scorer_rig import logged

VERSION = FACTORS.factor_set_version
SPECS = FACTORS.by_id()
ATR = SPECS["V_atr_pct_4h"]
"""标准化要 90 天基线、至少 270 个样本：没有回灌时是「积累中」。"""
CLOSED = next(spec for spec in FACTORS.factors if not spec.seedable)
NOW = T0 + DAY


def cell(spec: FactorSpec, ts_ms: int, raw: float | None = 1.0) -> FactorValue:
    return FactorValue(
        factor_id=spec.id, version=spec.version, ts_ms=ts_ms, official=ts_ms % (4 * HOUR) == 0,
        raw=raw, cat=None, norm=None, coverage=1.0, baseline_n=0, seed_share=0.0,
        reason="no_data" if raw is None else "short_baseline", as_of_ms=ts_ms,
    )  # fmt: skip


def history(days: int = 60, spec: FactorSpec = ATR) -> list[FactorValue]:
    """`T0` 之前若干天的正式格。"""
    rng = random.Random(1)  # noqa: S311
    grid = official_grid(T0 - days * DAY - 1, T0 - 1)
    return [cell(spec, ts_ms, rng.uniform(0.1, 0.9)) for ts_ms in grid]


def export(
    path: Path, values: Sequence[FactorValue], *, symbol: str = SYMBOL, version: str = VERSION,
    origin: Origin = "seed",
) -> Path:  # fmt: skip
    """写成研究侧 `export panel --seedable` 的样子：每行一个取值，旁边一份说明。"""
    lines = [encode_panel_line(PanelLine(symbol, version, origin, value)) for value in values]
    rows, checksum = write_lines(path, lines)
    note = PanelFileMeta(
        format=EXCHANGE_FORMAT, rows=rows, checksum=checksum, created_ms=T0,
        first_ms=values[0].ts_ms if values else None, last_ms=values[-1].ts_ms if values else None,
    )  # fmt: skip
    write_text(path.with_name(panel_meta_name(path.name)), dump_note(note))
    return path


def stored(store: P4Store, spec: FactorSpec = ATR) -> tuple[FactorValue, ...]:
    return store.factor_series(spec.id, spec.version, 0, NOW, official_only=False)


# ---------------------------------------------------------------- 起作用
def test_the_panel_has_a_full_baseline_on_the_first_day(
    repo: MarketRepo, store: P4Store, tmp_path: Path
) -> None:
    """回灌之前这个因子要积累 45 天才有标准化值；回灌之后第一格就有，并注明基线来自回灌。"""
    panel.seed(repo, store, start_ms=panel.TWO_WEEKS)
    panel.fed(store, panel.NINE)
    bare = _run_panel(repo, store, panel.NINE)
    assert (bare.norm, bare.reason) == (None, "short_baseline")
    import_baseline(store, FACTORS, export(tmp_path / "p.jsonl", history()), NOW)
    later = panel.NINE + 4 * HOUR
    repo.upsert_bars_1m(panel.wavy(panel.NINE, later))
    panel.fed(store, later)
    seeded = _run_panel(repo, store, later)
    assert seeded.reason is None
    assert seeded.norm is not None
    assert seeded.baseline_n == 362  # 60 天 × 6 格，加线上算过的 08:00 与 12:00 两格
    assert seeded.seed_share == pytest.approx(360 / 362)


def _run_panel(repo: MarketRepo, store: P4Store, ts_ms: int) -> FactorValue:
    panel.run(PanelJob(FACTORS, panel.TIMING), repo, store, ts_ms + panel.SETTLE)
    return next(v for v in store.factor_row(ts_ms) if v.factor_id == ATR.id)


def test_cells_come_in_marked_as_seed(store: P4Store, tmp_path: Path) -> None:
    values = history()
    found = import_baseline(store, FACTORS, export(tmp_path / "p.jsonl", values), NOW)
    assert stored(store) == tuple(values)
    assert (found.rows, found.offered, found.written, found.kept_live) == (360, 360, 360, 0)
    samples = store.samples(ATR.id, ATR.version, 0, NOW)
    assert {sample.origin for sample in samples} == {"seed"}


def test_live_cells_are_never_overwritten(store: P4Store, tmp_path: Path) -> None:
    values = history()
    live = replace(values[-1], raw=42.0)
    store.upsert_factor_values([live], "live")
    found = import_baseline(store, FACTORS, export(tmp_path / "p.jsonl", values), NOW)
    assert stored(store)[-1] == live
    assert (found.written, found.kept_live) == (359, 1)


def test_importing_twice_changes_nothing(store: P4Store, tmp_path: Path) -> None:
    path = export(tmp_path / "p.jsonl", history())
    import_baseline(store, FACTORS, path, NOW)
    before = stored(store)
    import_baseline(store, FACTORS, path, NOW)
    assert stored(store) == before


def test_big_files_are_written_in_batches(
    store: P4Store, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """常驻服务同时在写库，不能用一个大事务占着写锁。"""
    monkeypatch.setattr(_baseline_import, "_BATCH", 100)
    sizes: list[int] = []
    original = P4Store.upsert_factor_values

    def spy(self: P4Store, values: Sequence[FactorValue], origin: Origin) -> int:
        sizes.append(len(values))
        return original(self, values, origin)

    monkeypatch.setattr(P4Store, "upsert_factor_values", spy)
    values = history()
    import_baseline(store, FACTORS, export(tmp_path / "p.jsonl", values), NOW)
    assert sizes == [100, 100, 100, 60]
    assert stored(store) == tuple(values)


def test_the_import_leaves_an_audit_note(store: P4Store, tmp_path: Path) -> None:
    """回灌前后同一格重算会得到不同的标准化值：要查得到是哪一刻、用哪份文件回灌的。"""
    values = history()
    import_baseline(store, FACTORS, export(tmp_path / "p.jsonl", values), NOW)
    text = store.kv_get(AUDIT_KEY)
    assert text is not None
    note = json.loads(text)
    assert (note["at_ms"], note["file"], note["written"]) == (NOW, "p.jsonl", 360)
    assert (note["first_ms"], note["last_ms"]) == (values[0].ts_ms, values[-1].ts_ms)
    assert note["factor_set_version"] == VERSION
    assert len(note["checksum"]) == 64


# ---------------------------------------------------------------- 不该收的格
def test_cells_that_cannot_be_a_baseline_are_skipped_and_counted(
    store: P4Store, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    good = history(days=1)
    odd = [
        cell(CLOSED, T0 - 4 * HOUR), cell(ATR, T0 - 5 * HOUR), cell(ATR, T0 - 40 * DAY, None),
        replace(cell(ATR, T0 - 41 * DAY), version=ATR.version + 1),
        replace(cell(ATR, T0 - 42 * DAY), factor_id="X_gone"),
    ]  # fmt: skip
    found = import_baseline(store, FACTORS, export(tmp_path / "p.jsonl", [*good, *odd]), NOW)
    assert (found.rows, found.offered) == (len(good) + 5, len(good))
    assert stored(store) == tuple(good)
    assert store.factor_row(T0 - 4 * HOUR) == (good[-1],)
    assert logged(caplog, "baseline_cells_skipped")["skipped"] == {
        "不可回灌的因子": 1, "预览格": 1, "没有读数": 1, "因子或版本不在当前因子集": 2,
    }  # fmt: skip


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"symbol": "ETH"}, "ETH"),
        ({"version": "factors-v0"}, "factors-v0"),
        ({"origin": "live"}, "live"),
    ],
)
def test_files_of_another_kind_are_refused_whole(
    store: P4Store, tmp_path: Path, changes: dict[str, str], message: str
) -> None:
    path = export(tmp_path / "p.jsonl", history(), **changes)  # type: ignore[arg-type]
    with pytest.raises(ExchangeFileError, match=message):
        import_baseline(store, FACTORS, path, NOW)
    assert stored(store) == ()
    assert store.kv_get(AUDIT_KEY) is None


def test_cells_from_the_future_are_refused(store: P4Store, tmp_path: Path) -> None:
    path = export(tmp_path / "p.jsonl", [*history(), cell(ATR, NOW + 4 * HOUR)])
    with pytest.raises(ExchangeFileError, match="晚于现在"):
        import_baseline(store, FACTORS, path, NOW)
    assert stored(store) == ()


def test_a_file_with_nothing_usable_is_refused(store: P4Store, tmp_path: Path) -> None:
    for name, values in (("empty.jsonl", []), ("closed.jsonl", history(1, CLOSED))):
        with pytest.raises(ExchangeFileError, match="没有可回灌的格"):
            import_baseline(store, FACTORS, export(tmp_path / name, values), NOW)


def test_the_note_is_required_and_must_match(store: P4Store, tmp_path: Path) -> None:
    path = export(tmp_path / "p.jsonl", history())
    note = path.with_name(panel_meta_name(path.name))
    text = note.read_text(encoding="utf-8")
    note.unlink()
    with pytest.raises(ExchangeFileError, match=r"p\.jsonl\.meta\.json"):
        import_baseline(store, FACTORS, path, NOW)
    note.write_text("{}", encoding="utf-8")
    with pytest.raises(ExchangeFileError, match=r"p\.jsonl\.meta\.json"):
        import_baseline(store, FACTORS, path, NOW)
    note.write_text(text, encoding="utf-8")
    cut = path.read_text(encoding="utf-8").splitlines(keepends=True)[:-1]
    path.write_text("".join(cut), encoding="utf-8")
    with pytest.raises(ExchangeFileError, match="校验失败"):
        import_baseline(store, FACTORS, path, NOW)
    assert stored(store) == ()


def test_a_broken_line_is_named(store: P4Store, tmp_path: Path) -> None:
    path = export(tmp_path / "p.jsonl", history())
    path.write_text("{}\n" + path.read_text(encoding="utf-8"), encoding="utf-8")
    with pytest.raises(ExchangeFileError, match="第 1 行"):
        import_baseline(store, FACTORS, path, NOW)


# ---------------------------------------------------------------- 命令行
@pytest.fixture
def url(clean_env: pytest.MonkeyPatch, tmp_path: Path) -> str:
    found = f"sqlite:///{tmp_path / 'market.db'}"
    clean_env.setenv("RELAY_INGEST_SECRET", "p4-baseline-test")
    clean_env.setenv("MARKET_DB_URL", found)
    return found


def test_command_line_entry(url: str, tmp_path: Path) -> None:
    path = export(tmp_path / "p.jsonl", history())
    argv = ["import-baseline", "--file", str(path)]
    assert cli.main(argv, clock=FixedClock(NOW)) == 0
    repo = open_repo(url)
    assert len(stored(open_p4_store(repo, SYMBOL, NOW))) == 360
    repo.close()


def test_command_line_failures_exit_1(url: str, tmp_path: Path) -> None:
    assert cli.main(["import-baseline", "--file", str(tmp_path / "nope.jsonl")]) == 1
    path = export(tmp_path / "p.jsonl", history(), symbol="ETH")
    assert cli.main(["import-baseline", "--file", str(path)], clock=FixedClock(NOW)) == 1
