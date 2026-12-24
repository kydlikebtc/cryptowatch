"""`study events`：走真实研究库，检出有优势的事件、不碰留出集、三分位切点只来自开发区。"""

from __future__ import annotations

import math
import random
from collections.abc import Iterable, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from quant.exchange import encode_event
from quant.outcomes import OutcomeEvent
from quant.series import DAY_MS, HOUR_MS, Bar
from research.cli import main
from research.commands import CommandContext, StudyEventsArgs
from research.errors import StudyError
from research.storage.engine import open_store
from research.study._event_inputs import TercileCuts, values_at
from research.study.events import run_study_events
from research.study.splits import split_holdout

from . import study_world as w
from .synthetic import STEP

SPLIT = split_holdout(w.T0, w.END)
SEALED = StudyEventsArgs(None, (1, 4, 24), None, w.PANEL_ID, unseal_holdout=False)
OPENED = replace(SEALED, unseal_holdout=True)


def make_events(bars: Sequence[Bar]) -> list[OutcomeEvent]:
    """两条规则：`good` 多半挑在 4 小时后真的涨了的时刻触发（已知真相），`noise` 随机触发。"""
    rng = random.Random(8)  # noqa: S311
    opens = {bar.open_ms: bar.open for bar in bars}
    out: list[OutcomeEvent] = []
    for i, ts_ms in enumerate(range(w.T0, w.END, 12 * HOUR_MS)):
        rises = opens[ts_ms + 4 * HOUR_MS] > opens[ts_ms]
        if rises or rng.random() < 0.3:
            out.append(OutcomeEvent(f"g{i}", "good", "v1", "price", 1, "A", ts_ms,
                                    opens[ts_ms], "replay"))  # fmt: skip
        out.append(OutcomeEvent(f"n{i}", "noise", "v1", "flow", rng.choice((1, -1)), "B",
                                ts_ms + 7 * 60_000, None, "replay"))  # fmt: skip
    return out


@pytest.fixture(scope="module")
def seeded(tmp_path_factory: pytest.TempPathFactory) -> Path:
    bars = w.market()
    path = w.build_file(tmp_path_factory.mktemp("events") / "s.db", bars, w.panel(bars))
    return _add_events(path, make_events(bars))


def _add_events(path: Path, events: Iterable[OutcomeEvent]) -> Path:
    store = open_store(f"sqlite:///{path}")
    store.events.upsert_events(list(events))
    store.close()
    return path


@pytest.fixture
def ctx(seeded: Path, tmp_path: Path) -> CommandContext:
    return w.context(seeded, tmp_path)


def _rows(
    report: dict[str, Any], segment: str, rule_id: str, window_h: int
) -> list[dict[str, Any]]:
    studies = report["segments"][segment]["studies"]
    return [s for s in studies if (s["rule_id"], s["window_h"]) == (rule_id, window_h)]


def test_sealed_run_finds_the_rule_with_an_edge(ctx: CommandContext) -> None:
    assert run_study_events(ctx, SEALED) == 0
    (report,) = w.reports(ctx, "events")
    (good,) = _rows(report, "dev", "good", 4)
    assert good["ci_low_pct"] > 60
    assert good["edge_pct"] > 0.1
    assert good["sample_tag"] == "ok"
    assert good["edge_fdr_pass"]
    assert good["edge_q"] >= good["edge_p"]
    noise = _rows(report, "dev", "noise", 4)
    assert {row["dir"] for row in noise} == {1, -1}
    assert not any(row["edge_fdr_pass"] for row in noise)
    assert all(row["ci_low_pct"] < 50 < row["ci_high_pct"] for row in noise)
    assert list(report["segments"]) == ["dev"]
    assert report["holdout"]["checks"] is None
    dev = report["segments"]["dev"]
    assert report["head"]["n_hypotheses"] == 3 * 3 == dev["n_hypotheses"]
    assert report["head"]["lines"][0].startswith("本次检验了 9 个假设，")
    studies = dev["studies"]
    assert dev["n_edge_tested"] == sum(s["edge_p"] is not None for s in studies)
    assert dev["n_edge_passed"] == sum(s["edge_fdr_pass"] for s in studies)
    assert report["head"]["span_ms"] == [SPLIT.dev_from_ms, SPLIT.dev_to_ms]
    base = {row["window_h"]: row for row in dev["baseline"]}
    assert base[24]["n"] == report["head"]["n_bars"]
    assert base[24]["n_eff"] == pytest.approx(base[24]["n"] / 6)
    assert report["dropped"]["outside"] == 0
    assert report["dropped"]["embargo"] > 0
    assert report["dropped"]["sealed"] > 0
    assert report["split_factor"] is None


def test_sealed_segments_do_not_depend_on_holdout_data(ctx: CommandContext, tmp_path: Path) -> None:
    run_study_events(ctx, SEALED)
    bars = w.market()
    fake = w.build_file(
        tmp_path / "fake.db", w.tampered(bars, SPLIT.holdout_from_ms), w.panel(bars)
    )
    other = w.context(_add_events(fake, make_events(bars)), tmp_path / "other")
    run_study_events(other, SEALED)
    (mine,), (theirs,) = w.reports(ctx, "events"), w.reports(other, "events")
    assert mine["segments"] == theirs["segments"]
    assert mine["head"]["data_hash"] != theirs["head"]["data_hash"], "数据变了，版本必须变"


def test_unsealing_is_registered_and_compares_the_edge(ctx: CommandContext) -> None:
    run_study_events(ctx, OPENED)
    run_study_events(w.later(ctx), SEALED)
    first, second = w.reports(ctx, "events")
    assert (
        first["head"]["lines"][1]
        == second["head"]["lines"][1]
        == ("留出集已查看：本份数据 1 次 / 全部数据 1 次。")
    )
    assert first["dropped"]["sealed"] == 0
    checks = {(c["rule_id"], c["dir"], c["window_h"]): c for c in first["holdout"]["checks"]}
    assert checks["good", 1, 4]["same_sign"]
    assert checks["good", 1, 4]["holdout_n"] > 30
    assert first["head"]["n_hypotheses"] > second["head"]["n_hypotheses"]


def test_split_factor_uses_values_known_at_the_event_and_dev_cuts(ctx: CommandContext) -> None:
    run_study_events(ctx, replace(OPENED, split_factor=w.UP))
    run_study_events(w.later(ctx), replace(SEALED, split_factor=w.UP))
    opened, sealed = w.reports(ctx, "events")
    assert opened["split_factor"]["cuts"] == sealed["split_factor"]["cuts"]
    assert opened["segments"]["dev"] == sealed["segments"]["dev"]
    rows = {row["tercile"]: row for row in _rows(sealed, "dev", "noise", 4) if row["dir"] == 1}
    assert set(rows) == {None, "low", "mid", "high"}
    assert rows[None]["n"] == sum(rows[name]["n"] for name in ("low", "mid", "high"))
    assert rows["high"]["avg_ret_pct"] > rows["low"]["avg_ret_pct"], "切分因子本身有预测力"
    counted = [s for s in sealed["segments"]["dev"]["studies"] if s["win_rate_pct"] is not None]
    assert sealed["head"]["n_hypotheses"] == len(counted)


def test_events_file_without_a_panel_uses_its_own_span(ctx: CommandContext, tmp_path: Path) -> None:
    live = [replace(e, source="live") for e in make_events(w.market())]
    path = tmp_path / "live.jsonl"
    path.write_text("".join(encode_event(e) + "\n" for e in live), encoding="utf-8")
    run_study_events(ctx, replace(SEALED, events_file=path, panel_id=None))
    (report,) = w.reports(ctx, "events")
    assert report["input"] == {"origin": "file", "source": "live", "events": len(live)}
    assert report["split"]["dev_from_ms"] == w.T0
    assert report["split"]["holdout_to_ms"] >= live[-1].ts_ms
    assert report["panel_id"] is None


def test_events_outside_the_panel_are_dropped_and_counted(ctx: CommandContext) -> None:
    store = open_store(ctx.settings.db_url)
    early = OutcomeEvent("early", "good", "v1", "price", 1, "A", w.T0 - DAY_MS, 1.0, "replay")
    store.events.upsert_events([early])
    store.close()
    run_study_events(ctx, SEALED)
    (report,) = w.reports(ctx, "events")
    assert report["dropped"]["outside"] == 1


def test_bad_requests_are_refused(ctx: CommandContext, tmp_path: Path) -> None:
    empty = tmp_path / "empty.jsonl"
    empty.write_text("", encoding="utf-8")
    category = next(spec.id for spec in w.FACTORS.factors if spec.categories)
    for args, message in (
        (replace(SEALED, events_file=empty), "没有事件"),
        (replace(SEALED, panel_id="nope"), "面板不存在"),
        (replace(SEALED, split_factor="F_nope"), "不在 factors-v1 里"),
        (replace(SEALED, split_factor=category), "类别因子"),
        (replace(SEALED, split_factor=w.UP, panel_id=None), "同时给出面板"),
        (replace(SEALED, windows_h=()), "窗口"),
    ):
        with pytest.raises(StudyError, match=message):
            run_study_events(ctx, args)
    assert not ctx.settings.runs_dir.exists()


def test_a_panel_of_another_symbol_is_refused(ctx: CommandContext) -> None:
    store = open_store(ctx.settings.db_url)
    meta = store.panels.meta(w.PANEL_ID)
    assert meta is not None
    store.panels.save_meta(replace(meta, panel_id="eth", symbol="ETH"))
    store.close()
    with pytest.raises(StudyError, match="ETH"):
        run_study_events(ctx, replace(SEALED, panel_id="eth"))


def test_a_factor_without_values_cannot_split(ctx: CommandContext) -> None:
    with pytest.raises(StudyError, match="切不出三分位"):
        run_study_events(ctx, replace(SEALED, split_factor=w.NUMERIC[-1]))


def test_a_non_positive_price_is_an_error(ctx: CommandContext) -> None:
    store = open_store(ctx.settings.db_url)
    bad = OutcomeEvent("bad", "good", "v1", "price", 1, "A", w.T0 + DAY_MS, 0.0, "replay")
    store.events.upsert_events([bad])
    store.close()
    with pytest.raises(StudyError, match="触发价"):
        run_study_events(ctx, SEALED)


def test_tercile_cuts_and_event_time_lookup() -> None:
    cuts = TercileCuts.fit([float(i) for i in range(1, 10)])
    names = [cuts.name(float(i)) for i in range(1, 10)]
    assert names == ["low"] * 3 + ["mid"] * 3 + ["high"] * 3
    with pytest.raises(ValueError, match="NaN"):
        cuts.name(math.nan)
    at = [OutcomeEvent(str(ts), "r", "v", "c", 1, "A", ts, None, "live")
          for ts in (w.T0 - 1, w.T0, w.T0 + STEP - 1, w.T0 + STEP)]  # fmt: skip
    found = values_at(at, {w.T0: 0.5, w.T0 + 2 * STEP: 0.9})
    assert found == {str(w.T0): 0.5, str(w.T0 + STEP - 1): 0.5}, "不用后一格，也不用更旧的格"


def test_command_line_entry(ctx: CommandContext, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RESEARCH_DB_URL", ctx.settings.db_url)
    monkeypatch.setenv("RESEARCH_DATA_DIR", str(ctx.settings.data_dir))
    assert main(["study", "events", "--panel", w.PANEL_ID, "--split-by", w.UP]) == 0
    assert len(w.reports(ctx, "events")) == 1
