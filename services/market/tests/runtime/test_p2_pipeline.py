"""线上一轮 P2 的取数与出块细节：P1 的块、强平桶、24 小时前的痛点怎样进快照；梯度图的 P2 输入。"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from contract import samples
from market.calc.states import BreakoutTrack
from market.domain import SourceHealth
from market.domain_p2 import ExpiryStat, LiqBucket
from market.rules.structure_model import StructureRules
from market.runtime.barcache import BarCache
from market.runtime.p2.bootstrap import Bootstrap
from market.runtime.p2.live import LiveFrames, LiveParams
from market.runtime.p2.pipeline import P2Inputs, P2Pipeline
from market.runtime.p2.runner import Runner
from market.runtime.tuning import Tuning
from market.sentinel.types import EngineCfg, Snapshot
from market.storage import StorageError
from market.storage.repo import MarketRepo

from .p2_fakes import DAY, HOUR, MIN, T0, FakeCalcs, seed_bars

MINUTES = 1440
NOW = T0 + MINUTES * MIN + 30_000


class Rig:
    """一条装好的线上流水线，外加它每轮交给规则的快照。"""

    def __init__(
        self, repo: MarketRepo, rules: StructureRules, cfg: EngineCfg, fake: FakeCalcs
    ) -> None:
        self.snapshots: list[Snapshot] = []
        real = fake.evaluate_rules

        def spy(snapshot: Snapshot, prev: Any, cfg: Any, registry: Any) -> Any:
            self.snapshots.append(snapshot)
            return real(snapshot, prev, cfg, registry)

        calcs = replace(fake.calcs(), evaluate_rules=spy)
        params = LiveParams(
            perp_start_ms=lambda now_ms: now_ms - 30 * DAY, side_window_days=45,
            htf_limits={"1d": 400, "1w": 200}, dvol_stale_ms=HOUR,
        )  # fmt: skip
        self.pipeline = P2Pipeline(
            Runner(calcs, rules, cfg, "BTC"), repo,
            LiveFrames(repo, rules, "BTC", BarCache(repo), params),
        )  # fmt: skip
        seed_bars(repo, MINUTES)
        restored = Bootstrap(Runner(calcs, rules, cfg, "BTC"), repo, Tuning()).restore(NOW)
        assert restored is not None
        self.pipeline.adopt(restored)
        self.snapshots.clear()


@pytest.fixture
def rig(
    repo: MarketRepo, structure_rules: StructureRules, sentinel_cfg: EngineCfg, fake: FakeCalcs
) -> Rig:
    return Rig(repo, structure_rules, sentinel_cfg, fake)


def test_p1_blocks_liquidations_and_yesterdays_max_pain_reach_the_rules(
    rig: Rig, repo: MarketRepo
) -> None:
    options = samples.build_options_block()
    yesterday = NOW - 24 * HOUR
    repo.insert_expiry_stats(
        [
            ExpiryStat("BTC", yesterday - 50 * MIN, "2026-12-25", 90_000.0, 10.0),  # 容差之外
            ExpiryStat("BTC", yesterday - 20 * MIN, "2026-12-25", 95_000.0, 11.0),
            ExpiryStat("BTC", yesterday + 5 * MIN, "2026-12-25", 96_000.0, 12.0),  # 离得最近
            ExpiryStat("BTC", yesterday + 5 * MIN, "2027-01-29", 99_000.0, 13.0),
        ]
    )
    repo.upsert_liq_buckets([LiqBucket("bybit", "BTC", NOW - 3 * MIN, 5.0, 7.0, 2, True, True)])
    health = (SourceHealth("binance.rest", ok=True, last_ok_ms=NOW),)

    inputs = P2Inputs(
        NOW, 97_000.0, samples.build_market_block(), samples.build_derivatives_block(), options,
        options_fresh=True, health=health,
    )  # fmt: skip
    result = rig.pipeline.run(inputs)

    (snapshot,) = rig.snapshots
    assert snapshot.available >= {"structure", "bars", "health", "liq", "basis", "options"}
    assert snapshot.options == options
    assert snapshot.health == health
    assert [b.venue for b in snapshot.liq] == ["bybit"]
    assert [(s.expiry, s.max_pain) for s in snapshot.expiry_stats_prev] == [
        ("2026-12-25", 96_000.0), ("2027-01-29", 99_000.0),
    ]  # fmt: skip
    recorded = repo.expiry_stats("BTC", NOW, NOW + 1)  # 本轮的痛点记了一笔，明天此时用
    assert len(recorded) == len(options.expiries)
    assert set(result.blocks) == {"range", "pivots", "sentinels"}
    assert result.extras is not None

    rig.pipeline.run(P2Inputs(NOW + MIN, 97_000.0, options=options))  # 沿用的旧期权块不重复记
    assert len(repo.expiry_stats("BTC", NOW, NOW + DAY)) == len(recorded)


def test_missing_inputs_only_narrow_what_the_rules_may_use(
    rig: Rig, repo: MarketRepo, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.pipeline.run(P2Inputs(NOW, None))
    assert rig.snapshots[-1].available == {"structure", "traps", "bars", "spot_flow", "health"}
    assert rig.snapshots[-1].expiry_stats_prev == ()

    def locked(*args: Any) -> Any:
        raise StorageError("库被锁住了")

    monkeypatch.setattr(repo, "liq_buckets", locked)
    result = rig.pipeline.run(P2Inputs(NOW + MIN, 97_000.0, options=samples.build_options_block()))
    assert result.failed == ()  # 强平桶读不出：只少这一样，这一轮照常
    assert "liq" not in rig.snapshots[-1].available
    assert "range" in result.blocks


def test_rules_without_the_optional_parameters_get_no_extra_inputs(
    repo: MarketRepo, structure_rules: StructureRules, sentinel_cfg: EngineCfg, fake: FakeCalcs
) -> None:
    rules = {k: v for k, v in sentinel_cfg.rules.items() if k not in ("liq_burst", "maxpain_shift")}
    bare = Rig(repo, structure_rules, sentinel_cfg.model_copy(update={"rules": rules}), fake)
    repo.upsert_liq_buckets([LiqBucket("bybit", "BTC", NOW - MIN, 5.0, 7.0, 2, True, True)])
    bare.pipeline.run(P2Inputs(NOW, 97_000.0, options=samples.build_options_block()))
    assert (bare.snapshots[-1].liq, bare.snapshots[-1].expiry_stats_prev) == ((), ())


def test_ladder_inputs_carry_every_breakout_in_time_order(rig: Rig) -> None:
    def track(timeframe: Any, brk_ms: int) -> BreakoutTrack:
        return BreakoutTrack(
            timeframe, brk_ms - HOUR, 98_000.0, 96_000.0, 1, 98_100.0, 99_000.0, 100_000.0,
            brk_ms, 98_200.0, None, None, 98_500.0,
        )  # fmt: skip

    states = rig.pipeline._states
    assert states is not None
    with_tracks = replace(
        states,
        box_4h=replace(
            states.box_4h,
            breakout=replace(
                states.box_4h.breakout, active=track("4h", T0 + 9 * HOUR),
                past=(track("4h", T0 + HOUR),),
            ),
        ),
        box_1h=replace(
            states.box_1h,
            breakout=replace(states.box_1h.breakout, past=(track("1h", T0 + 5 * HOUR),)),
        ),
    )  # fmt: skip
    rig.pipeline._states = with_tracks

    result = rig.pipeline.run(P2Inputs(NOW, 97_000.0))

    assert result.extras is not None
    assert [(t.timeframe, t.brk_ms) for t in result.extras.breakouts] == [
        ("4h", T0 + HOUR), ("1h", T0 + 5 * HOUR), ("4h", T0 + 9 * HOUR),
    ]  # fmt: skip
    assert result.extras.now_ms == NOW
    assert result.extras.range_block == result.blocks["range"]


def test_no_range_block_means_no_ladder_inputs(
    repo: MarketRepo, structure_rules: StructureRules, sentinel_cfg: EngineCfg, fake: FakeCalcs
) -> None:
    rig = Rig(repo, structure_rules, sentinel_cfg, fake)
    rig.pipeline._prev = None  # 上一轮也没有箱体可沿用
    fake.broken = {"advance:4h"}
    result = rig.pipeline.run(P2Inputs(NOW, 97_000.0))
    assert result.failed == ("range",)
    assert "range" not in result.blocks
    assert result.extras is None
    assert {"pivots", "sentinels"} <= set(result.blocks)


@pytest.mark.parametrize(
    "bad",
    [
        {"p2_step_min": 7}, {"p2_step_min": 30}, {"p2_step_min": 0}, {"p2_catchup_gap_min": 0},
        {"p2_rebuild_retry_s": 0}, {"p2_history_dvol_stale_h": -1}, {"notify_close_s": 0},
        {"collect_budget_ratio": 0}, {"publish_budget_ratio": 2}, {"backfill_interval_s": 0},
        {"backfill_retry_s": 0}, {"backfill_gap_retry_h": 0},
        {"catchup_max_min": 0}, {"spot_pair_max_skew_s": 0},
    ],
)  # fmt: skip
def test_tuning_rejects_values_that_cannot_work(bad: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match=r"必须|需要"):
        Tuning(**bad)
