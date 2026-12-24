"""疑似拐点任务的流程：补算、冻结、判定、重估、重启、补丁，以及截断重算结果相同。"""

from __future__ import annotations

import json
import shutil
from dataclasses import replace
from importlib import resources
from pathlib import Path

import pytest

from contract import samples
from market.config import Settings
from market.p4.api import NOTHING, P4Job
from market.p4.hooks import _checked
from market.p4.owed_slots import OWED_KEY
from market.p4.panel_job import PANEL_FACTOR_SET
from market.p4.storage import P4Store, open_p4_store
from market.p4.suspect_book import open_book
from market.p4.suspect_job import SuspectJob, build_job
from market.p4.suspect_rules import SUSPECT_FILE, load_config
from market.p4.suspect_state import STATE_KEY, SuspectState
from market.p4.suspect_truth import PIVOTS_KEY, Truth, read_truth
from market.storage.repo import open_repo
from quant.factors.spec import factors_filename
from quant.pivots.models import DEFAULT_PIVOTS_FILE, load_pivot_rules
from quant.pivots.truth import PivotRow
from quant.rules import RulesError, read_rules
from quant.series import Point

from ..helpers import HOUR, MIN, SYMBOL, T0
from .rig import H4, MONDAY, SETTLED, START, WEEK, MemoryReader, Rig, put_panel, row, suspected

NOW = T0 + SETTLED


def other_rig(rig: Rig) -> Rig:
    """同样的行情、全新的库。"""
    repo = open_repo("sqlite://")
    return Rig(repo, open_p4_store(repo, SYMBOL, T0), rig.settings, rig.structure, rig.bars,
               rig.metrics)  # fmt: skip


def rows_of(rig: Rig) -> tuple[PivotRow, ...]:
    return rig.store.pivot_rows(0, T0 + 10_000 * H4)


def state_of(rig: Rig) -> SuspectState:
    raw = rig.store.kv_get(STATE_KEY)
    assert raw is not None
    return SuspectState.model_validate_json(raw)


def rules_dir(path: Path, **pivots: object) -> Path:
    """一份外部规则目录；`pivots` 覆盖疑似拐点规则的顶层字段。"""
    task = resources.files("market.p4").joinpath("rules", SUSPECT_FILE)
    (path / SUSPECT_FILE).write_text(task.read_text("utf-8"), "utf-8")
    name = factors_filename(PANEL_FACTOR_SET)
    with resources.as_file(resources.files("quant.rules").joinpath(name)) as source:
        shutil.copy(source, path / name)
    data = {**read_rules(DEFAULT_PIVOTS_FILE), **pivots}
    (path / DEFAULT_PIVOTS_FILE).write_text(json.dumps(data, ensure_ascii=False), "utf-8")
    return path


# ---------------------------------------------------------------- 流程
def test_first_start_catches_up_in_batches(rig: Rig) -> None:
    first = rig.run(NOW, panel=False)
    assert first.available is False
    assert first.reason is not None
    assert "正在补算历史 4H K 线" in first.reason
    assert first.models == ()
    view = rig.drain(NOW)
    assert view.available is True
    assert view.as_of_ms == T0
    assert [m.id for m in view.models] == ["M1", "M2", "M3", "M4"]
    assert state_of(rig).cursor_ms == T0
    rows = rows_of(rig)
    assert len(rows) > 20
    assert {r.is_pivot for r in rows} >= {True, False}
    assert all(r.conditions[0].hit is True for r in rows), "只有创新高 / 新低的条才有样本行"


def test_rows_start_where_the_truth_starts(rig: Rig) -> None:
    rig.drain(NOW)
    first = rig.zigzag.confirmed[0].extreme_ms
    assert START < first <= rows_of(rig)[0].bar_ms


def test_verdicts_follow_the_p2_pivots(rig: Rig) -> None:
    """命中行的极值邻域里确有同方向的已确认拐点，且判定时刻就是它的确认时刻。"""
    rig.drain(NOW)
    pivots = {(p.kind, p.confirmed_ms): p.extreme_ms for p in rig.zigzag.confirmed}
    hits = [r for r in rows_of(rig) if r.is_pivot]
    assert hits
    for hit in hits:
        assert hit.decided_ms is not None
        assert abs(pivots[hit.kind, hit.decided_ms] - hit.bar_ms) <= H4


def test_live_run_equals_a_later_recomputation(rig: Rig) -> None:
    """逐根推进 60 根，与事后一次补算：冻结的条件、判定、判定时刻逐条相同。"""
    rig.metrics = {"p2.div.active_dir": tuple(Point(T0 + i * H4, T0 + i * H4, (-1.0) ** i, None)
                                              for i in range(-300, 100))}  # fmt: skip
    rig.drain(NOW)
    seen: dict[int, tuple[PivotRow, ...]] = {}
    for i in range(1, 61):
        rig.run(NOW + i * H4)
        seen[T0 + i * H4] = rows_of(rig)
    later = other_rig(rig)
    for i in range(1, 61):
        put_panel(later.store, T0 + i * H4)
    put_panel(later.store, T0)
    later.drain(NOW + 60 * H4)
    first = later.zigzag.confirmed[0].extreme_ms
    mine = [r for r in rows_of(rig) if r.bar_ms >= first]
    assert mine == [r for r in rows_of(later) if r.bar_ms >= first]
    # 任一时刻 T：当时库里的已决行 = 最终结果里 decided_ms ≤ T 的行。
    for t_ms, then in seen.items():
        final = [r for r in rows_of(rig) if r.decided_ms is not None and r.decided_ms <= t_ms]
        assert [r for r in then if r.is_pivot is not None] == final


def test_every_cycle_patches_the_block_without_recomputing(rig: Rig) -> None:
    view = rig.drain(NOW)
    before = state_of(rig)
    again = rig.cycle(NOW + MIN)
    assert suspected(again) == view
    assert _checked("pivots", again.patched["pivots"]) == again.patched["pivots"]
    assert state_of(rig) == before
    # pivots 块每 900 秒才发一次：不在本轮的块里就不打补丁，但进度照常推进
    rig.feed_p2(NOW + H4)
    put_panel(rig.store, T0 + H4)
    assert rig.cycle(NOW + H4, {}) == NOTHING
    assert state_of(rig).cursor_ms == T0 + H4


def test_restart_restores_the_same_view(rig: Rig) -> None:
    view = rig.drain(NOW)
    rows, state = rows_of(rig), state_of(rig)
    rig.restart()
    assert suspected(rig.cycle(NOW + MIN)) == view
    assert (rows_of(rig), state_of(rig)) == (rows, state)


def test_nothing_without_p2(rig: Rig) -> None:
    rig.feed_p2(NOW)
    assert rig.cycle(NOW, ready=False) == NOTHING
    assert rig.store.kv_get(STATE_KEY) is None


def test_no_confirmed_pivots_yet(rig: Rig) -> None:
    rig.bars = rig.bars[:10]
    view = rig.run(START + 10 * H4 + SETTLED)
    assert view.available is False
    assert view.reason is not None
    assert "没有真值" in view.reason


def test_view_returns_after_the_truth_was_missing(rig: Rig) -> None:
    view = rig.drain(NOW)
    rig.repo.delete_calc_states()
    assert suspected(rig.cycle(NOW + MIN)).available is False
    rig.save_zigzag(NOW)
    assert suspected(rig.cycle(NOW + 2 * MIN)) == view


def test_unreadable_zigzag_state_is_treated_as_missing(rig: Rig) -> None:
    rig.feed_p2(NOW)
    record = rig.repo.load_calc_state("zigzag:small")
    assert record is not None
    rig.repo.save_calc_state(replace(record, payload="{}"))
    assert suspected(rig.cycle(NOW)).available is False


# ---------------------------------------------------------------- 等面板
def test_the_newest_bar_waits_for_the_panel(rig: Rig) -> None:
    rig.drain(NOW)
    close = T0 + H4
    view = rig.run(close + SETTLED, panel=False)
    assert (view.available, view.as_of_ms) == (True, T0), "等的时候照常展示上一根"
    put_panel(rig.store, close, ["F_zspot_4h"])
    assert suspected(rig.cycle(close + 3 * MIN)).as_of_ms == T0, "残缺的面板不算到了"
    put_panel(rig.store, close)
    assert suspected(rig.cycle(close + 4 * MIN)).as_of_ms == close


def test_the_panel_is_not_waited_for_forever(rig: Rig) -> None:
    rig.drain(NOW)
    close = T0 + H4
    rig.feed_p2(close + 64 * MIN)
    assert suspected(rig.cycle(close + 64 * MIN)).as_of_ms == T0
    assert suspected(rig.cycle(close + 65 * MIN)).as_of_ms == close


def test_a_panel_that_is_still_owed_is_waited_for(rig: Rig) -> None:
    """合着盖子的夜里面板可能晚几个小时，但一定会来：等它，别拿空的条件定下来。"""
    rig.drain(NOW)
    close = T0 + H4
    rig.store.kv_set(OWED_KEY, f"[{close}]", close)
    rig.feed_p2(close + 5 * HOUR)
    assert suspected(rig.cycle(close + 5 * HOUR)).as_of_ms == T0
    put_panel(rig.store, close)
    rig.store.kv_set(OWED_KEY, "[]", close)
    assert suspected(rig.cycle(close + 5 * HOUR + MIN)).as_of_ms == close


def test_an_owed_panel_is_not_waited_for_longer_than_a_week(rig: Rig) -> None:
    """面板任务停用了、欠账没人清：不能一直卡着。"""
    rig.drain(NOW)
    close = T0 + H4
    rig.store.kv_set(OWED_KEY, f"[{close}]", close)
    rig.feed_p2(close + WEEK)
    assert suspected(rig.cycle(close + WEEK - MIN)).as_of_ms == T0
    rig.cycle(close + WEEK)
    assert state_of(rig).cursor_ms >= close


def test_missing_panel_means_unavailable_conditions(rig: Rig) -> None:
    rig.drain(NOW, panel=False)
    reasons = {c.reason for r in rows_of(rig) for c in r.conditions if c.id in {"X6", "X8", "X9"}}
    assert reasons == {"no_data"}


def test_a_gap_in_the_last_bars_is_not_a_quiet_no(rig: Rig) -> None:
    rig.drain(NOW)
    rig.bars = tuple(b for b in rig.bars if b.close_ms != T0 - 2 * H4)
    view = rig.run(NOW + H4)
    assert view.available is False
    assert view.reason is not None
    assert "数据不完整" in view.reason


# ---------------------------------------------------------------- 每周重估
def test_first_estimate_is_the_latest_monday_only(rig: Rig) -> None:
    rig.drain(NOW)
    last = MONDAY - WEEK
    assert state_of(rig).week_ms == last
    assert rig.store.latest_combo_week(NOW) == last
    assert rig.store.combo_stats(last - WEEK) == ()
    stats = rig.store.combo_stats(last)
    assert len(stats) == 240
    assert not any(s.active for s in stats), "一周达标不激活"
    picks = state_of(rig).picks
    assert len(picks) == 8
    kept = [p for p in picks if p.threshold == 100]
    assert {p.fixed_ms for p in kept} == {T0}, "没换阈值的，从启动那一刻起才算样本外"


def test_estimate_runs_once_on_monday(rig: Rig) -> None:
    rig.drain(NOW)
    before = MONDAY - H4
    for close in range(T0 + H4, before + 1, H4):
        rig.run(close + SETTLED)
    assert state_of(rig).week_ms == MONDAY - WEEK
    view = rig.run(MONDAY + SETTLED)
    assert state_of(rig).week_ms == MONDAY
    assert view.combos is not None
    assert (view.combos.reestimated_ms, view.combos.next_ms) == (MONDAY, MONDAY + WEEK)


def test_missed_weeks_are_replayed_in_order(rig: Rig) -> None:
    """停机三周后补上，与一直在线的结果相同：组合、连续周数、阈值与选定时刻。"""
    asleep, end = other_rig(rig), MONDAY + 2 * WEEK
    for each in (rig, asleep):
        each.drain(NOW)
    for close in range(T0 + H4, end + 1, H4):
        rig.run(close + SETTLED)
        put_panel(asleep.store, close)
    asleep.drain(end + SETTLED)
    assert state_of(asleep) == state_of(rig)
    assert rows_of(asleep) == rows_of(rig)
    for week in (MONDAY, MONDAY + WEEK, end):
        assert asleep.store.combo_stats(week) == rig.store.combo_stats(week)
        assert len(rig.store.combo_stats(week)) == 240


def test_imported_combos_are_continued(rig: Rig, store: P4Store) -> None:
    donor = other_rig(rig)
    donor.drain(NOW)
    imported = tuple(replace(s, week_ms=MONDAY - 2 * WEEK, active=True, streak=3, qualified=True,
                             activated_ms=MONDAY - 3 * WEEK)
                     for s in donor.store.combo_stats(MONDAY - WEEK))  # fmt: skip
    store.upsert_combo_stats(imported)
    rig.drain(NOW)
    stats = store.combo_stats(MONDAY - WEEK)
    assert stats
    assert all(s.active and s.streak == (4 if s.qualified else -1) for s in stats)


# ---------------------------------------------------------------- 规则与真值的变化
def test_new_rule_version_starts_a_new_epoch(rig: Rig, tmp_path: Path) -> None:
    rig.drain(NOW)
    old = len(rows_of(rig))
    rig.restart(rules_dir(tmp_path, rule_version="pivot-models-v2"))
    view = suspected(rig.cycle(NOW + MIN))
    assert view.available is True
    assert view.rule_version == "pivot-models-v2"
    assert view.combos is not None
    assert (view.combos.rows_total, view.combos.reestimated_ms) == (0, None)
    assert all(m.n == 0 and m.precision_pct is None for m in view.models)
    assert len(rows_of(rig)) == old, "旧行留着，只是不参与新版本的统计"
    assert state_of(rig).rows_from_ms == T0


def test_unreadable_state_starts_over(rig: Rig) -> None:
    view = rig.drain(NOW)
    rows = rows_of(rig)
    rig.store.kv_set(STATE_KEY, "{}", NOW)
    rig.store.kv_set(PIVOTS_KEY, "[]", NOW)
    rig.restart()
    assert rig.drain(NOW) == view
    assert rows_of(rig) == rows


def test_archive_outlives_the_p2_window(rig: Rig) -> None:
    """P2 只留最近 30 枚；档案里更早的不丢。"""
    rig.drain(NOW)
    full = rig.zigzag
    assert len(full.confirmed) > 6
    rig.zigzag = replace(full, confirmed=full.confirmed[-4:])
    rig.save_zigzag(NOW)
    rig.cycle(NOW + MIN)
    raw = rig.store.kv_get(PIVOTS_KEY)
    assert raw is not None
    data = json.loads(raw)
    assert len(data["pivots"]) == len(full.confirmed)
    assert data["from_ms"] == full.confirmed[0].extreme_ms


def test_a_hole_in_the_truth_restarts_it(rig: Rig, caplog: pytest.LogCaptureFixture) -> None:
    rig.drain(NOW)
    full = rig.zigzag
    pivot = {"kind": "high", "price": 1.0, "extreme_ms": START - 9 * H4, "confirmed_ms": START}
    old = {"from_ms": START, "pivots": [pivot]}
    rig.store.kv_set(PIVOTS_KEY, json.dumps(old), NOW)
    with caplog.at_level("WARNING"):
        rig.cycle(NOW + MIN)
    assert "suspect_truth_gap" in caplog.text
    raw = rig.store.kv_get(PIVOTS_KEY)
    assert raw is not None
    assert json.loads(raw)["from_ms"] == full.confirmed[0].extreme_ms


def test_verdicts_wait_for_p2(rig: Rig) -> None:
    """P2 落后于 K 线时不抢判：「越过」不能跑在还不知道的拐点前面。"""
    rig.drain(NOW)
    lagging = replace(rig.zigzag, cursor_ms=T0 - 40 * H4,
                      confirmed=tuple(p for p in rig.zigzag.confirmed
                                      if p.confirmed_ms <= T0 - 39 * H4))  # fmt: skip
    fresh = other_rig(rig)
    fresh.zigzag = lagging
    fresh.save_zigzag(NOW)
    for _ in range(9):
        fresh.cycle(NOW)
    decided = [r.decided_ms for r in rows_of(fresh) if r.decided_ms is not None]
    assert decided
    assert max(decided) <= T0 - 39 * H4
    assert state_of(fresh).cursor_ms == T0 - 39 * H4


# ---------------------------------------------------------------- 装配
def test_build_job(settings: Settings, store: P4Store, tmp_path: Path) -> None:
    job = build_job(settings, store)
    assert isinstance(job, SuspectJob)
    assert isinstance(job, P4Job)
    assert (job.name, job.due(0)) == ("suspect", True)
    with pytest.raises(RulesError):
        build_job(settings.model_copy(update={"p4_rules_dir": tmp_path}), store)
    config = load_config(rules_dir(tmp_path))
    assert config.pivots.rule_version == "pivot-models-v1"
    # 面板最迟拖到整点结束前两轮（60 分钟内）：等得比它短就会白白丢掉条件
    assert config.task.panel_wait_min > HOUR // MIN


def test_wrong_block_type_is_ignored(rig: Rig) -> None:
    rig.feed_p2(NOW)
    assert rig.cycle(NOW, {"pivots": samples.build_range_block()}) == NOTHING


def test_a_break_beyond_the_known_truth_is_not_a_verdict(rig: Rig) -> None:
    """重启时 P2 的游标可能比本任务的旧：它还没处理的条里有没有拐点不知道，「越过」先不算数。"""
    close = T0 - 5 * H4
    rig.store.insert_pivot_rows([row(close, pivot=None)])
    top = max(b.high for b in rig.bars if abs(b.close_ms - close) <= H4)
    peak = replace(rig.bars[0], open_ms=T0 - 2 * H4, close_ms=T0 - H4, high=top * 2)
    calm = [replace(b, high=min(b.high, top)) for b in rig.bars if b.close_ms <= T0]
    reader = MemoryReader([peak if b.open_ms == peak.open_ms else b for b in calm])
    state = SuspectState(rule_version="v", rows_from_ms=0, cursor_ms=T0, picks=())
    rules = load_pivot_rules()

    def verdict(known_ms: int) -> tuple[bool | None, int | None]:
        book = open_book(rig.store, reader, state, Truth(START, known_ms, ()), rules)
        return book.rows[0].is_pivot, book.rows[0].decided_ms

    assert verdict(T0 - 2 * H4) == (None, None)
    assert verdict(T0) == (False, T0 - H4)


def test_misaligned_imported_week_is_ignored(rig: Rig, caplog: pytest.LogCaptureFixture) -> None:
    donor = other_rig(rig)
    donor.drain(NOW)
    crooked = MONDAY - WEEK - H4
    rig.store.upsert_combo_stats(
        [replace(s, week_ms=crooked) for s in donor.store.combo_stats(MONDAY - WEEK)]
    )
    with caplog.at_level("WARNING"):
        rig.drain(NOW)
    assert "suspect_combo_week_misaligned" in caplog.text
    assert state_of(rig).week_ms == MONDAY - WEEK


def test_archive_drops_what_no_window_needs(rig: Rig) -> None:
    """超出保留期的拐点丢掉，真值的起点跟着往后挪。"""
    rig.feed_p2(NOW)
    pivots = rig.zigzag.confirmed
    keep_ms = T0 - pivots[-3].confirmed_ms + 1
    truth = read_truth(rig.repo, rig.store, NOW, keep_ms)
    assert truth is not None
    assert len(truth.pivots) == 3
    assert truth.from_ms == pivots[-3].extreme_ms
