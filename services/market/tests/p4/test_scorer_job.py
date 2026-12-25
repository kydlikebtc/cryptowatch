"""评分任务：出块、只追加落库、小时预览不落库、影子隔离、披露与历史、事后重算。"""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from market.config import Settings
from market.p4 import scorer_job
from market.p4.score_rules import load_bound
from market.p4.score_track import ScoreTrack
from market.p4.scorer_job import build_job, rescore
from market.p4.storage import P4Store, ScoreRecord
from market.storage import StorageError
from market.storage.repo import MarketRepo
from quant.factors.spec import FactorSet
from quant.rules import RulesError, read_rules
from quant.scorer.model import load_scorer
from quant.scorer.score import score_row
from quant.series import OFFICIAL_STEP_MS, official_grid

from .helpers import DAY, HOUR, MIN, T0
from .scorer_rig import (
    EIGHT,
    FACTORS,
    LIVE,
    NINE,
    NOON,
    PANEL,
    SETTLE,
    TRAINED,
    ScorerRig,
    bullish,
    forget_panel,
    logged,
    put_panel,
    trained_rules,
    write_rules,
)

LOGGER = "market.p4.scorer_job"


@pytest.fixture
def rig(clean_env: pytest.MonkeyPatch, repo: MarketRepo, store: P4Store) -> ScorerRig:
    clean_env.setenv("RELAY_INGEST_SECRET", "unit-test-secret")
    clean_env.setenv("RELAY_INGEST_URL", "http://relay.test")
    return ScorerRig(repo, store, Settings())


@pytest.fixture
def both(rig: ScorerRig, tmp_path: Path) -> ScorerRig:
    """线上先验等权版 + 影子定权版。"""
    folder = write_rules(tmp_path, trained_rules())
    rig.restart(p4_rules_dir=folder, scorer_shadow=TRAINED)
    return rig


# ---------------------------------------------------------------- 时机
def test_waits_for_the_panel_of_this_hour(rig: ScorerRig) -> None:
    put_panel(rig.store, EIGHT, bullish())
    assert rig.block(EIGHT + SETTLE).preview is None
    assert not rig.job.due(EIGHT + 59 * MIN)
    assert rig.run(NINE) is None  # 九点那一行还没有：照旧，不把同一个块再发一遍
    assert rig.run(NINE + SETTLE) is None
    put_panel(rig.store, NINE, bullish())
    assert rig.run(NINE + SETTLE + MIN) is not None
    assert not rig.job.due(NINE + 59 * MIN)
    assert rig.run(NINE + HOUR) is None  # 上一个整点的预览留着，等新的来换


def test_nothing_goes_out_before_the_official_row(rig: ScorerRig) -> None:
    assert rig.run(EIGHT + SETTLE) is None
    assert rig.run(NINE + SETTLE) is None
    assert rig.stored() == ()


def test_an_official_row_is_scored_without_waiting_for_the_hour(rig: ScorerRig) -> None:
    """补算只交来了正式格、当前整点还在等：先出正式分，预览到了再补发一次。"""
    put_panel(rig.store, EIGHT, bullish())
    block = rig.block(NINE + 30 * MIN)
    assert (block.as_of_ms, block.live.score, block.preview) == (EIGHT, 100, None)
    assert rig.run(NINE + 31 * MIN) is None
    put_panel(rig.store, NINE, bullish(-1.0))
    again = rig.block(NINE + 32 * MIN)
    assert again.preview is not None
    assert (again.as_of_ms, again.preview.as_of_ms) == (EIGHT, NINE)
    assert [record.ts_ms for record in rig.stored()] == [EIGHT]


def test_an_official_row_stored_just_after_the_hour_is_scored_at_once(rig: ScorerRig) -> None:
    """合着盖子时这可能是几个小时里唯一的一轮。"""
    put_panel(rig.store, EIGHT, bullish())
    assert rig.block(EIGHT + 3 * HOUR + MIN // 3).as_of_ms == EIGHT


def test_rows_that_came_after_their_slot_are_scored_too(both: ScorerRig) -> None:
    """两格的面板夜里都晚到：每一格各留一条分数，页面显示较新的那一格。"""
    for ts_ms, norm in ((T0 + 4 * HOUR, 0.5), (EIGHT, 1.0)):
        put_panel(both.store, ts_ms, bullish(norm))
    late = NOON + 10 * MIN
    block = both.block(late)
    assert (block.as_of_ms, block.live.score, block.preview) == (EIGHT, 100, None)
    assert [(item.ts_ms, item.score) for item in block.history] == [
        (T0 + 4 * HOUR, 54), (EIGHT, 100),
    ]  # fmt: skip
    kept = {(r.ts_ms, r.role, r.created_ms) for r in both.stored()}
    assert kept == {
        (ts_ms, role, late) for ts_ms in (T0 + 4 * HOUR, EIGHT) for role in ("live", "shadow")
    }
    assert both.run(late + MIN) is None
    put_panel(both.store, NOON, bullish())
    assert both.block(late + 2 * MIN).as_of_ms == NOON


def test_a_row_that_came_a_week_late_is_scored_too(rig: ScorerRig) -> None:
    """面板最多欠一周（见 `owed_slots`），分数得跟得上它。"""
    put_panel(rig.store, EIGHT - 7 * DAY, bullish(0.5))
    put_panel(rig.store, EIGHT, bullish())
    rig.block(EIGHT + SETTLE)
    assert [record.ts_ms for record in rig.stored()] == [EIGHT - 7 * DAY, EIGHT]


def test_a_shadow_score_alone_does_not_count_as_scored(rig: ScorerRig) -> None:
    """只留下影子的分数、线上那条没写成的格，线上还是要补。"""
    rig.past([1], EIGHT, role="shadow", scorer_version=TRAINED)
    for ts_ms in (T0 + 4 * HOUR, EIGHT):
        put_panel(rig.store, ts_ms, bullish())
    rig.block(EIGHT + SETTLE)
    kept = [record.ts_ms for record in rig.stored() if record.role == "live"]
    assert kept == [T0 + 4 * HOUR, EIGHT]


def test_a_new_version_does_not_score_the_slots_of_the_old_one(
    rig: ScorerRig, tmp_path: Path
) -> None:
    """换了线上版本：旧版本已经打过分的格不拿新版本补打，否则像是新版本当时就在线上。"""
    put_panel(rig.store, T0 + 4 * HOUR, bullish())
    rig.block(T0 + 4 * HOUR + SETTLE)
    rig.restart(p4_rules_dir=write_rules(tmp_path, trained_rules()), scorer_live=TRAINED)
    put_panel(rig.store, EIGHT, bullish())
    rig.block(EIGHT + SETTLE)
    assert {(r.ts_ms, r.scorer_version) for r in rig.stored()} == {
        (T0 + 4 * HOUR, "scorer_v0_1"), (EIGHT, TRAINED),
    }  # fmt: skip


# ---------------------------------------------------------------- 正式格与预览
def test_an_official_hour_is_stored_and_has_no_preview(rig: ScorerRig) -> None:
    put_panel(rig.store, EIGHT, bullish())
    block = rig.block(EIGHT + SETTLE)
    assert (block.as_of_ms, block.symbol, block.preview, block.shadow) == (EIGHT, "BTC", None, None)
    assert (block.live.score, block.live.band, block.live.band_label) == (
        100,
        "strong_bull",
        "强多",
    )
    assert (block.live.status, block.live.trained) == ("experimental", None)
    assert (block.live.coverage, block.live.core_coverage) == (0.96, 0.95)
    assert (block.live.n_used, block.live.n_total) == (18, 19)
    (record,) = rig.stored()
    assert (record.ts_ms, record.source, record.role, record.official) == (
        EIGHT, "live", "live", True,
    )  # fmt: skip
    assert (record.score, record.band, record.created_ms) == (100, "strong_bull", EIGHT + SETTLE)
    assert record.config_hash == block.live.config_hash == LIVE.config_hash
    assert len(record.contributions) == 19


def test_other_hours_only_preview(rig: ScorerRig) -> None:
    put_panel(rig.store, EIGHT, bullish())
    put_panel(rig.store, NINE, bullish(-1.0))
    block = rig.block(NINE + SETTLE)
    assert (block.as_of_ms, block.live.score) == (EIGHT, 100)
    assert block.preview is not None
    # 两个类别因子仍是满分偏多，所以不是 −100
    assert (block.preview.as_of_ms, block.preview.score) == (NINE, -85)
    assert [record.ts_ms for record in rig.stored()] == [EIGHT]  # 预览不落库
    assert [item.ts_ms for item in block.history] == [EIGHT]


def test_too_little_data_means_no_score_instead_of_zero(rig: ScorerRig) -> None:
    put_panel(rig.store, EIGHT, {"F_zspot_24h": 1.0})
    put_panel(rig.store, NINE, {})
    block = rig.block(NINE + SETTLE)
    assert (block.live.score, block.live.band, block.live.band_label) == (None, None, "数据不足")
    assert block.live.coverage == 0.10
    assert block.preview is not None
    assert (block.preview.score, block.preview.coverage) == (None, 0.0)
    assert (block.history, block.range_30d) == ((), None)
    (record,) = rig.stored()
    assert (record.score, record.band) == (None, None)


# ---------------------------------------------------------------- 只追加
def test_a_restart_never_rewrites_a_stored_score(rig: ScorerRig) -> None:
    put_panel(rig.store, EIGHT, bullish())
    first = rig.block(EIGHT + SETTLE)
    before = rig.stored()
    rig.restart()
    again = rig.block(EIGHT + 30 * MIN)
    assert rig.stored() == before
    assert again == first


def test_a_different_recompute_is_reported_and_ignored(
    rig: ScorerRig, caplog: pytest.LogCaptureFixture
) -> None:
    put_panel(rig.store, EIGHT, bullish())
    rig.block(EIGHT + SETTLE)
    before = rig.stored()
    rig.restart()
    forget_panel(rig.store, EIGHT)
    put_panel(rig.store, EIGHT, bullish(0.5))
    with caplog.at_level("ERROR", logger=LOGGER):
        rig.block(EIGHT + 30 * MIN)
    assert rig.stored() == before
    fields = logged(caplog, "score_differs_from_stored")
    assert (fields["stored"], fields["computed"], fields["ts_ms"]) == (100, 54, EIGHT)


# ---------------------------------------------------------------- 影子
def test_live_and_shadow_are_scored_and_stored_side_by_side(both: ScorerRig) -> None:
    put_panel(both.store, EIGHT, {**bullish(), "F_zspot_4h": -1.0})
    block = both.block(EIGHT + SETTLE)
    assert block.shadow is not None
    assert (block.live.score, block.shadow.score) == (92, 79)  # 4 分与 10 分的差别
    assert (block.shadow.scorer_version, block.shadow.status) == (TRAINED, "calibrated")
    assert block.shadow.trained is not None
    assert block.shadow.trained.run_id == "fit-test"
    roles = {(r.scorer_version, r.role, r.source, r.score) for r in both.stored()}
    assert roles == {("scorer_v0_1", "live", "live", 92), (TRAINED, "shadow", "live", 79)}
    assert [item.score for item in block.history] == [92]  # 历史只有线上版本


def test_the_shadow_changes_nothing_but_its_own_section(rig: ScorerRig, tmp_path: Path) -> None:
    put_panel(rig.store, EIGHT, bullish(0.5))
    alone = rig.block(EIGHT + SETTLE)
    rig.restart(p4_rules_dir=write_rules(tmp_path, trained_rules()), scorer_shadow=TRAINED)
    paired = rig.block(EIGHT + SETTLE + MIN)
    assert paired.shadow is not None
    assert paired.shadow_track is not None
    without = {"shadow": None, "shadow_track": None, "disclosure": alone.disclosure}
    assert paired.model_copy(update=without) == alone
    extra = set(paired.disclosure.notes) - set(alone.disclosure.notes)
    assert extra == {LIVE.rules.notes.shadow}


def test_a_shadow_that_cannot_be_loaded_only_loses_itself(
    rig: ScorerRig, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level("ERROR", logger=LOGGER):
        rig.restart(scorer_shadow="scorer_v404")
    assert logged(caplog, "scorer_shadow_disabled")["scorer_version"] == "scorer_v404"
    put_panel(rig.store, EIGHT, bullish())
    block = rig.block(EIGHT + SETTLE)
    assert (block.live.score, block.shadow) == (100, None)
    assert LIVE.rules.notes.shadow not in block.disclosure.notes


@pytest.mark.parametrize("stage", ["score", "store"])
def test_a_shadow_that_fails_at_runtime_does_not_touch_the_live_score(
    both: ScorerRig, stage: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    insert = both.store.insert_scores

    def bad_score(row: Any, scorer: Any, factors: Any) -> Any:
        if scorer.rules.scorer_version == TRAINED:
            raise ValueError("影子算崩了")
        return score_row(row, scorer, factors)

    def bad_insert(records: Sequence[ScoreRecord]) -> int:
        if records[0].role == "shadow":
            raise StorageError("影子写不进去")
        return insert(records)

    if stage == "score":
        monkeypatch.setattr(scorer_job, "score_row", bad_score)
    else:
        monkeypatch.setattr(both.store, "insert_scores", bad_insert)
    put_panel(both.store, EIGHT, bullish())
    with caplog.at_level("ERROR", logger=LOGGER):
        block = both.block(EIGHT + SETTLE)
    assert (block.live.score, block.shadow) == (100, None)
    assert [record.role for record in both.stored()] == ["live"]
    assert logged(caplog, "scorer_shadow_failed")["scorer_version"] == TRAINED


def test_the_live_rules_must_load(rig: ScorerRig) -> None:
    with pytest.raises(RulesError):
        build_job(rig.settings.model_copy(update={"scorer_live": "scorer_v404"}), rig.store)


# ---------------------------------------------------------------- 各用各的因子集
def test_the_live_version_keeps_its_factor_set_while_the_table_shows_the_panel_one(
    rig: ScorerRig,
) -> None:
    put_panel(rig.store, EIGHT, bullish())
    block = rig.block(EIGHT + SETTLE)
    assert block.factor_set_version == PANEL.factor_set_version != FACTORS.factor_set_version
    assert (block.live.config_hash, block.live.score) == ("05991043542c", 100)
    assert block.live.factor_set_version == FACTORS.factor_set_version
    extra = {row.id: row for row in block.factors if row.id not in FACTORS.ids}
    assert set(extra) == set(PANEL.ids) - set(FACTORS.ids)
    assert {(row.layer, row.weight, row.points) for row in extra.values()} == {("watch", 0, None)}


@pytest.mark.parametrize("version", ["scorer_v0_2", "scorer_v1_0"])
def test_a_shadow_bound_to_the_newer_factor_set_runs_beside_the_live_one(
    rig: ScorerRig, version: str
) -> None:
    rig.restart(scorer_shadow=version)
    put_panel(rig.store, EIGHT, {**bullish(), "F_cvd_px_gap": 1.0, "V_atr_pct_4h": 1.0})
    block = rig.block(EIGHT + SETTLE)
    assert block.shadow is not None
    assert (block.live.score, block.shadow.scorer_version) == (100, version)
    bound = (block.live.factor_set_version, block.shadow.factor_set_version)
    assert bound == (FACTORS.factor_set_version, PANEL.factor_set_version)
    if version == "scorer_v0_2":  # 同权重、只换绑因子集：分数必须一样
        assert block.shadow.score == block.live.score
    assert {(r.scorer_version, r.role) for r in rig.stored()} == {
        ("scorer_v0_1", "live"), (version, "shadow"),
    }  # fmt: skip
    assert block.shadow_track is not None
    assert [row.scorer_version for row in block.shadow_track.rows] == ["scorer_v0_1", version]
    assert (block.shadow_track.since_ms, block.shadow_track.days) == (EIGHT, 0)


def test_until_the_new_factors_arrive_the_table_shows_the_old_set(rig: ScorerRig) -> None:
    """刚换因子集：线上分数不等新因子，先出块；新因子补齐后再出一次，分数不变。"""
    for ts_ms in (EIGHT, NINE):
        put_panel(rig.store, ts_ms, bullish(), FACTORS)
    first = rig.block(NINE + SETTLE)
    assert first.factor_set_version == FACTORS.factor_set_version
    assert first.preview is not None
    assert rig.run(NINE + SETTLE + MIN) is None  # 没有新东西，不重复出
    put_panel(rig.store, EIGHT, bullish(-1.0))  # 已经落库的不会被改写，只补上缺的
    second = rig.block(NINE + SETTLE + 2 * MIN)
    assert second.factor_set_version == PANEL.factor_set_version
    assert (second.live, second.history) == (first.live, first.history)
    put_panel(rig.store, NINE, bullish(-1.0))
    rig.run(NINE + SETTLE + 3 * MIN)
    assert len(rig.stored()) == 1


def test_a_shadow_scores_the_slot_stored_before_the_switch(rig: ScorerRig) -> None:
    """换版那一刻的正式格只有旧因子：影子的规则不给新因子权重，照样算得出。"""
    put_panel(rig.store, EIGHT, bullish(), FACTORS)
    rig.restart(scorer_shadow="scorer_v0_2")
    block = rig.block(EIGHT + SETTLE)
    assert block.shadow is not None
    assert block.shadow.score == 100


def test_the_factor_behind_the_crowding_hint_is_needed_even_without_a_weight(
    rig: ScorerRig,
) -> None:
    """scorer_v1_0 不给资金费率权重，拥挤提示却要看它：缺了不能当作「不拥挤」照样打分。"""
    bound = load_bound("scorer_v1_0")
    hint = bound.scorer.rules.conflict.factor
    assert hint not in {w.factor for w in bound.scorer.rules.weights if w.weight > 0}
    put_panel(rig.store, EIGHT, {hint: 1.0})
    found = rig.store.factor_row(EIGHT)
    row = bound.scoring_row(rig.store.symbol, EIGHT, found)
    assert row is not None
    assert row.get(hint) is not None
    without = tuple(value for value in found if value.factor_id != hint)
    assert bound.scoring_row(rig.store.symbol, EIGHT, without) is None


def test_a_shadow_whose_factors_are_missing_waits_without_an_error(
    rig: ScorerRig, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    weights = [
        {**item, "factor": "P_ls_acct"} if item["factor"] == "F_zspot_4h" else item
        for item in trained_rules()["weights"]
    ]
    rules = trained_rules(factor_set_version="factors-v2", weights=weights)
    rig.restart(p4_rules_dir=write_rules(tmp_path, rules), scorer_shadow=TRAINED)
    put_panel(rig.store, EIGHT, bullish(), FACTORS)
    with caplog.at_level("INFO", logger=LOGGER):
        block = rig.block(EIGHT + SETTLE)
    assert (block.live.score, block.shadow, block.shadow_track) == (100, None, None)
    assert logged(caplog, "scorer_shadow_waiting")["scorer_version"] == TRAINED


def _changed_panel(folder: Path, **changes: Any) -> Path:
    """面板的因子集里把 `F_zspot_24h` 改掉几个字段。"""
    data = read_rules("factors_v2.json")
    factors = [{**f, **changes} if f["id"] == "F_zspot_24h" else f for f in data["factors"]]
    (folder / "factors_v2.json").write_text(json.dumps({**data, "factors": factors}), "utf-8")
    return folder


@pytest.mark.parametrize("changes", [{"version": 9}, {"fn": "cvd_z_other"}, {"enabled": False}])
def test_a_live_version_the_panel_cannot_feed_is_refused_at_start(
    rig: ScorerRig, tmp_path: Path, changes: dict[str, Any]
) -> None:
    """同名因子换了版本或算法：分数会悄悄变掉，所以启动就报错。"""
    folder = _changed_panel(write_rules(tmp_path), **changes)
    with pytest.raises(RulesError, match="F_zspot_24h"):
        build_job(rig.settings.model_copy(update={"p4_rules_dir": folder}), rig.store)


def test_a_changed_label_or_grade_does_not_matter(rig: ScorerRig, tmp_path: Path) -> None:
    folder = _changed_panel(write_rules(tmp_path), label="改了名字", note="说明也改了")
    rig.restart(p4_rules_dir=folder)
    put_panel(rig.store, EIGHT, bullish())
    assert rig.block(EIGHT + SETTLE).live.score == 100


def test_rows_give_the_registered_direction_next_to_the_scored_one(rig: ScorerRig) -> None:
    """回测定权版可以给没有预设方向的因子一个计分方向：两个方向都下发，页面才说得清。"""
    registered = {spec.id: spec.prior_sign for spec in PANEL.factors}
    put_panel(rig.store, EIGHT, {**bullish(), "F_cvd_px_gap": 1.0, "V_atr_pct_4h": 1.0})
    rows = rig.block(EIGHT + SETTLE).factors
    assert {row.id: row.prior_sign for row in rows} == registered
    assert all(row.sign == row.prior_sign for row in rows), "先验等权版的方向就是预设方向"
    rig.restart(scorer_live="scorer_v1_0")
    rows = rig.block(EIGHT + SETTLE).factors
    assert {row.id: row.prior_sign for row in rows} == registered
    assert any(row.weight and row.prior_sign == 0 for row in rows)


# ---------------------------------------------------------------- 检验结论与影子对照
def test_factor_rows_carry_their_own_evidence_or_none(rig: ScorerRig) -> None:
    put_panel(rig.store, EIGHT, bullish())
    rows = {row.id: row for row in rig.block(EIGHT + SETTLE).factors}
    opposite = rows["F_zspot_24h"].evidence
    assert opposite is not None
    assert opposite.verdict == "opposite"
    assert rows["S_wave_phase"].evidence is None
    folds = {w.folds for row in rows.values() if row.evidence for w in row.evidence.windows}
    assert len(folds) > 1  # 折数不恒为 18，照文件给


def test_without_the_evidence_file_the_scores_go_out_all_the_same(
    rig: ScorerRig, tmp_path: Path
) -> None:
    put_panel(rig.store, EIGHT, bullish())
    with_file = rig.block(EIGHT + SETTLE)
    folder = write_rules(tmp_path)
    (folder / "evidence_v1.json").unlink()
    rig.restart(p4_rules_dir=folder)
    block = rig.block(EIGHT + SETTLE + MIN)
    assert (block.live.score, block.live.evidence) == (with_file.live.score, None)
    assert {row.evidence for row in block.factors} == {None}
    assert "没有读到这一版在长历史上的检验结论。" in block.disclosure.notes


def test_no_shadow_means_no_track(rig: ScorerRig) -> None:
    put_panel(rig.store, EIGHT, bullish())
    block = rig.block(EIGHT + SETTLE)
    assert (block.shadow, block.shadow_track, block.replayed) == (None, None, ())


def test_a_track_that_fails_only_loses_itself(
    both: ScorerRig, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def broken(*_: Any, **__: Any) -> Any:
        raise StorageError("收益读不出来")

    monkeypatch.setattr(ScoreTrack, "build", broken)
    put_panel(both.store, EIGHT, bullish())
    with caplog.at_level("ERROR", logger=LOGGER):
        block = both.block(EIGHT + SETTLE)
    assert block.shadow is not None
    assert (block.live.score, block.shadow_track) == (100, None)
    assert logged(caplog, "score_track_failed")["scorer_version"] == TRAINED


def test_the_track_counts_what_both_versions_stored(both: ScorerRig) -> None:
    trained = load_scorer(TRAINED, FACTORS, rules_dir=both.settings.p4_rules_dir)
    both.past([20] * 12, EIGHT)
    changes = {"role": "shadow", "scorer_version": TRAINED, "config_hash": trained.config_hash}
    both.past([20] * 6, EIGHT, **changes)
    both.past([20], EIGHT - 9 * DAY, **{**changes, "config_hash": "0" * 12})  # 另一份配置不算
    put_panel(both.store, EIGHT, bullish())
    track = both.block(EIGHT + SETTLE).shadow_track
    assert track is not None
    assert (track.since_ms, track.days, track.days_need) == (EIGHT - DAY, 1, 60)
    assert [row.slots for row in track.rows] == [7, 7]
    assert [row.filled_24h for row in track.rows] == [0, 0]  # 库里没有 K 线：只给个数


# ---------------------------------------------------------------- 事后补算的点
def test_replayed_points_are_kept_apart_from_what_was_published(rig: ScorerRig) -> None:
    """补算的只填当时没有记录的格；当时记着「数据不足」的格也算有记录。"""
    rig.past([10, None], EIGHT)
    replay = {"source": "replay", "role": "shadow"}
    rig.past([1, 2, 3, 4], EIGHT, **replay)
    rig.past([9], EIGHT - 31 * DAY, **replay)
    rig.past([8], EIGHT - 2 * DAY, config_hash="0" * 12, **replay)
    put_panel(rig.store, EIGHT, bullish())
    block = rig.block(EIGHT + SETTLE)
    step = OFFICIAL_STEP_MS
    assert [(p.ts_ms, p.score) for p in block.replayed] == [
        (EIGHT - 4 * step, 1), (EIGHT - 3 * step, 2),
    ]  # fmt: skip
    assert [point.score for point in block.history] == [10, 100]
    assert block.range_30d is not None
    assert block.range_30d.min == 10  # 区间只看当时发布过的


# ---------------------------------------------------------------- 历史与区间
def test_history_is_thirty_days_of_the_live_version_without_nulls(rig: ScorerRig) -> None:
    rig.past([7] * 200, EIGHT)  # 33 天多
    rig.past([None], EIGHT - 40 * DAY)
    rig.past([55], EIGHT, scorer_version="scorer_other")
    rig.past([66], EIGHT, config_hash="0" * 12)
    rig.past([77], EIGHT, source="replay")
    put_panel(rig.store, EIGHT, bullish())
    block = rig.block(EIGHT + SETTLE)
    times = [item.ts_ms for item in block.history]
    assert times == list(official_grid(EIGHT - 30 * DAY, EIGHT))
    assert len(times) == 180
    assert {item.score for item in block.history[:-1]} == {7}


def test_null_scores_leave_a_gap(rig: ScorerRig) -> None:
    rig.past([10, None, 30], EIGHT)
    put_panel(rig.store, EIGHT, bullish())
    block = rig.block(EIGHT + SETTLE)
    assert [item.score for item in block.history] == [10, 30, 100]
    assert block.history[1].ts_ms - block.history[0].ts_ms == 2 * OFFICIAL_STEP_MS


def test_range_uses_linear_percentiles(rig: ScorerRig) -> None:
    rig.past(list(range(0, 100, 10)), EIGHT)
    put_panel(rig.store, EIGHT, bullish())
    found = rig.block(EIGHT + SETTLE).range_30d
    assert found is not None
    assert (found.min, found.max, found.p10, found.p90) == (0, 100, 10.0, 90.0)


def test_a_single_score_is_its_own_range(rig: ScorerRig) -> None:
    put_panel(rig.store, EIGHT, bullish())
    found = rig.block(EIGHT + SETTLE).range_30d
    assert found is not None
    assert (found.min, found.p10, found.p90, found.max) == (100, 100.0, 100.0, 100)


# ---------------------------------------------------------------- 因子表
def test_every_factor_is_listed_in_order_with_its_own_reason(rig: ScorerRig) -> None:
    readings = {**bullish(), "F_zspot_24h": None, "V_rv_ratio": 0.4}
    put_panel(rig.store, EIGHT, readings)
    block = rig.block(EIGHT + SETTLE)
    assert [row.id for row in block.factors] == [spec.id for spec in PANEL.factors]
    rows = {row.id: row for row in block.factors}
    missing = rows["F_zspot_24h"]
    assert (missing.reason, missing.points, missing.weight) == ("no_data", None, 10)
    watch = rows["V_rv_ratio"]
    assert (watch.layer, watch.weight, watch.points, watch.norm) == ("watch", 0, None, 0.4)
    assert watch.sign == FACTORS.by_id()["V_rv_ratio"].prior_sign
    unlicensed = rows["E_stable_chg_7d"]
    assert (unlicensed.norm, unlicensed.points, unlicensed.weight) == (1.0, None, 4)
    category = rows["P_oi_px_quadrant"]
    assert (category.cat, category.points, category.layer) == ("open_long", 4.0, "satellite")
    funding = rows["P_funding_8h"]
    assert (funding.sign, funding.points, funding.parity) == (-1, 10.0, "proxy")
    assert (funding.baseline_n, funding.seed_share, funding.as_of_ms) == (180, 0.25, EIGHT)


def test_top_factors_are_labelled_and_limited(rig: ScorerRig) -> None:
    put_panel(rig.store, EIGHT, bullish())
    top = rig.block(EIGHT + SETTLE).live.top
    assert len(top) == 5
    assert [item.points for item in top] == [10.0, 10.0, 10.0, 6.0, 6.0]
    labels = {spec.id: spec.label for spec in FACTORS.factors}
    assert all(item.label == labels[item.factor_id] for item in top)


def test_crowding_is_flagged_without_changing_the_score(rig: ScorerRig) -> None:
    put_panel(rig.store, EIGHT, {**bullish(), "P_funding_8h": 0.9})
    live = rig.block(EIGHT + SETTLE).live
    assert live.score == 79
    assert live.conflict.active
    assert live.conflict.reason is not None
    assert "95" in live.conflict.reason


# ---------------------------------------------------------------- 披露
def test_the_prior_version_discloses_what_the_long_history_said(rig: ScorerRig) -> None:
    """权重不是回测定的，但已经用长历史检验过：两件事都要说，「没有经过回测」不再出现。"""
    put_panel(rig.store, EIGHT, bullish())
    block = rig.block(EIGHT + SETTLE)
    found = block.disclosure
    assert (found.sample, found.ic, found.hypotheses_tested) == (None, None, None)
    assert not found.holdout_checked
    notes = LIVE.rules.notes
    assert found.notes[2:] == (notes.proxy, notes.unlicensed)
    assert "权重与方向是预设的，不是由回测定的" in found.notes[0]
    assert "和一直给 0 分没有明显区别" in found.notes[1]
    assert not any("没有经过回测" in note for note in found.notes)
    assert block.live.evidence is not None
    assert (block.live.evidence.verdict, block.live.evidence.in_sample) == (
        "not_significant", False,
    )  # fmt: skip


def test_a_fitted_version_discloses_its_sample(rig: ScorerRig, tmp_path: Path) -> None:
    rig.restart(p4_rules_dir=write_rules(tmp_path, trained_rules()), scorer_live=TRAINED)
    put_panel(rig.store, EIGHT, bullish())
    block = rig.block(EIGHT + SETTLE)
    found = block.disclosure
    assert found.sample is not None
    assert found.ic is not None
    assert (found.sample.span_days, found.sample.n_bars, found.sample.n_eff) == (730, 4_380, 730)
    assert (found.ic.window_h, found.ic.value, found.ic.t_adj, found.ic.n_eff) == (
        24,
        0.04,
        2.1,
        60,
    )
    assert (found.hypotheses_tested, found.holdout_checked) == (90, True)
    assert block.live.trained is not None
    assert block.live.trained.from_ms == T0 - 800 * DAY


def test_an_unchecked_holdout_gives_no_ic(rig: ScorerRig, tmp_path: Path) -> None:
    base = trained_rules()
    unchecked = {**base["provenance"], "holdout": {"checked": False}}
    rules = {**base, "status": "experimental", "provenance": unchecked}
    rig.restart(p4_rules_dir=write_rules(tmp_path, rules), scorer_live=TRAINED)
    put_panel(rig.store, EIGHT, bullish())
    found = rig.block(EIGHT + SETTLE).disclosure
    assert (found.ic, found.holdout_checked, found.hypotheses_tested) == (None, False, 90)


def test_days_online_count_from_the_first_stored_live_score(rig: ScorerRig) -> None:
    rig.past([1], EIGHT - 20 * DAY, role="shadow")  # 当影子的日子不算
    rig.past([1, 2], EIGHT - 9 * DAY)
    first = EIGHT - 9 * DAY - 2 * OFFICIAL_STEP_MS + SETTLE
    put_panel(rig.store, EIGHT, bullish())
    found = rig.block(EIGHT + SETTLE).disclosure
    assert (found.live_since_ms, found.live_days) == (first, 9)
    rig.restart()
    put_panel(rig.store, NOON, bullish())
    assert rig.block(NOON + SETTLE).disclosure.live_since_ms == first
    put_panel(rig.store, NOON + HOUR, bullish())
    assert rig.block(NOON + HOUR + SETTLE).disclosure.live_since_ms == first


def test_a_version_promoted_within_the_slot_starts_now(both: ScorerRig) -> None:
    """影子刚改成线上，这一格已经以影子身份落过库：不改写，上线时刻从现在算。"""
    put_panel(both.store, EIGHT, bullish())
    both.block(EIGHT + SETTLE)
    both.restart(scorer_live=TRAINED, scorer_shadow="scorer_v0_1")
    block = both.block(EIGHT + 20 * MIN)
    assert (block.live.scorer_version, block.disclosure.live_since_ms) == (
        TRAINED, EIGHT + 20 * MIN,
    )  # fmt: skip
    assert {(r.scorer_version, r.role) for r in both.stored()} == {
        ("scorer_v0_1", "live"), (TRAINED, "shadow"),
    }  # fmt: skip


def test_the_log_carries_what_is_needed_to_explain_a_score(
    rig: ScorerRig, caplog: pytest.LogCaptureFixture
) -> None:
    put_panel(rig.store, EIGHT, {**bullish(), "F_zspot_24h": None})
    with caplog.at_level("INFO", logger=LOGGER):
        rig.block(EIGHT + SETTLE)
    fields = logged(caplog, "score_block_built")
    assert (fields["as_of_ms"], fields["score"], fields["coverage"]) == (EIGHT, 100, 0.86)
    assert fields["excluded"] == {"F_zspot_24h": "missing", "E_stable_chg_7d": "unlicensed"}
    assert fields["config_hash"] == LIVE.config_hash


# ---------------------------------------------------------------- 事后重算
def test_rescore_adds_replay_rows_and_leaves_the_live_ones_alone(
    rig: ScorerRig, tmp_path: Path
) -> None:
    folder = write_rules(tmp_path, trained_rules())
    fresh = load_scorer(TRAINED, FACTORS, rules_dir=folder)
    for ts_ms in (T0, T0 + 4 * HOUR, NINE):
        put_panel(rig.store, ts_ms, bullish())
    put_panel(rig.store, EIGHT, {})
    rig.past([5], EIGHT)
    live = rig.stored(source="live")
    report = rescore(rig.store, FACTORS, fresh, (T0 - 1, NOON), NOON)
    assert (report.grids, report.scored, report.skipped, report.inserted) == (4, 3, 1, 3)
    assert rig.stored(source="live") == live
    replay = rig.stored(source="replay")
    assert [(r.ts_ms, r.score, r.role) for r in replay] == [
        (T0, 100, "shadow"), (T0 + 4 * HOUR, 100, "shadow"), (EIGHT, None, "shadow"),
    ]  # fmt: skip
    again = rescore(rig.store, FACTORS, fresh, (T0 - 1, NOON), NOON + HOUR)
    assert again.inserted == 0
    assert rig.stored(source="replay") == replay


def test_rescore_fills_the_slots_stored_before_the_factor_set_changed(rig: ScorerRig) -> None:
    """新版评分绑定新因子集，旧格里没有新因子；它不给那些因子权重，就能补算。"""
    bound = load_bound("scorer_v0_2")
    put_panel(rig.store, EIGHT, bullish(), FACTORS)
    put_panel(rig.store, NOON, {}, FactorSet(factor_set_version="x", factors=FACTORS.factors[:5]))
    report = rescore(rig.store, bound.factors, bound.scorer, (T0, NOON), NOON)
    assert (report.grids, report.scored, report.skipped) == (3, 1, 2)
    (row,) = rig.stored(source="replay")
    assert (row.ts_ms, row.score, row.scorer_version) == (EIGHT, 100, "scorer_v0_2")


def test_rescore_of_an_empty_span_does_nothing(rig: ScorerRig) -> None:
    report = rescore(rig.store, FACTORS, LIVE, (T0, T0 + HOUR), NOON)
    assert (report.grids, report.inserted) == (0, 0)
