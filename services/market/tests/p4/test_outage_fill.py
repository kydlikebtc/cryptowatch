"""停机补格不看未来（真实计算器）：停机跨 1 个、3 个整点，补出来的与不停机时逐值相同。

线上一侧每分钟推进一轮；停机一侧照样写状态、消失一段时间，再从库里的状态补算回来。行情每一刻
都在变，所以只要有一格多看了一根 K 线，下面的比较就会不同。
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import closing
from dataclasses import dataclass, field
from functools import partial

import pytest

from market.domain import DvolPoint
from market.p4.api import CycleCtx
from market.p4.storage import open_p4_store
from market.p4.structure_feed import StructureFeed, StructureTiming
from market.p4.structure_fill import GridBox
from market.rules.p2 import load_sentinel_rules
from market.rules.structure_model import StructureRules
from market.runtime.p2.bootstrap import Bootstrap
from market.runtime.p2.calcs import default_calcs
from market.runtime.p2.history import History, HistoryParams, load_history
from market.runtime.p2.runner import Runner
from market.runtime.p2.states import Meta, P2States, init_states, save_meta, save_states
from market.runtime.p2.step import Stepper
from market.runtime.tuning import Tuning
from market.sentinel.types import EngineCfg
from market.storage.repo import MarketRepo, open_repo
from quant.series import Point

from .helpers import HOUR, MIN, SYMBOL, T0
from .structure_rig import END, Scale, clear_p4, p2_points, reader, seed_waves

TIMING = StructureTiming(2 * MIN, 5 * MIN)
STALE = 15 * MIN
START = END - 4 * HOUR - 5 * MIN
STOP = END + 4 * MIN
ONE = range(END - 90 * MIN, END - 40 * MIN)
"""停机只跨过 END − 1h 一个整点。"""
THREE = range(END - 3 * HOUR - 20 * MIN, END - 30 * MIN)
"""跨过 END − 3h、− 2h、− 1h。"""
FIRST = -5 * 1440
"""K 线从 `T0` 之前 5 天开始：7 天窗口再加 3 天基线，`F_zperp_7d` 才算得出来。"""
Points = Mapping[str, tuple[Point, ...]]


@pytest.fixture(scope="module")
def rules(structure_rules: StructureRules) -> StructureRules:
    """样本只有 11 天：把助推因子的基线下限降到 3 天、DVOL 降到 2 点，五个因子才都算得出来。"""
    boosters = structure_rules.wave.boosters.model_copy(
        update={"min_base_days": 3.0, "dvol_min_points": 2}
    )
    wave = structure_rules.wave.model_copy(update={"boosters": boosters})
    return structure_rules.model_copy(update={"wave": wave})


@pytest.fixture(scope="module")
def cfg() -> EngineCfg:
    return load_sentinel_rules()


@dataclass
class World:
    """一份行情库，外加从头推进到 `START` 的状态；每次 `play` 都从那里开始。"""

    repo: MarketRepo
    rules: StructureRules
    cfg: EngineCfg
    history: History = field(init=False)
    ready: P2States = field(init=False)

    def __post_init__(self) -> None:
        params = HistoryParams(END + 5 * MIN, 10 * MIN, STALE)
        self.history = load_history(self.repo, self.rules, SYMBOL, params)
        zero = init_states(default_calcs(), self.rules)
        self.ready = self._stepper().step(zero, self.history.frame(START), isolate=False)[0]

    def _stepper(self) -> Stepper:
        return Stepper(default_calcs(), self.rules)

    def _save(self, states: P2States, now_ms: int) -> None:
        version = self.rules.rule_version
        self.repo.delete_calc_states()
        save_states(self.repo, states, None, version, now_ms)
        save_meta(self.repo, Meta(T0 + FIRST * MIN, now_ms), version, now_ms)

    def _restore(self, now_ms: int, box: GridBox) -> P2States:
        runner = Runner(default_calcs(), self.rules, self.cfg, SYMBOL)
        listener = partial(box.take, dvol_stale_ms=STALE)
        restored = Bootstrap(runner, self.repo, Tuning(), listener).restore(now_ms)
        assert restored is not None
        assert restored.mode == "catchup"
        return restored.states

    def play(
        self, down: range = range(0), *, keep: Points | None = None, unwritten: int | None = None
    ) -> Points:
        """每分钟一轮跑到 `STOP`；`down` 里的时刻进程不在。

        `keep` 是事先就在库里的点；`unwritten` 那一轮推进了状态，却没来得及写序列。
        """
        store = open_p4_store(self.repo, SYMBOL, START)
        clear_p4(self.repo)
        store.insert_points(keep or {})
        states, stepper = self.ready, self._stepper()
        box = GridBox(self.rules)
        feed = StructureFeed(self.repo, store, self.rules, TIMING, box)
        for minute_ms in range(START, STOP, MIN):
            now_ms = minute_ms + 20_000
            if minute_ms in down:
                continue
            if down and minute_ms == down.stop:  # 新进程：什么都不记得，只有库
                states, stepper = self._restore(now_ms, box), self._stepper()
                feed = StructureFeed(self.repo, store, self.rules, TIMING, box)
            states, out = stepper.step(states, self.history.frame(now_ms), isolate=False)
            if minute_ms != unwritten:
                feed.run(CycleCtx(now_ms, {}, out), reader(self.repo, store, now_ms))
            if minute_ms + MIN in down and minute_ms not in down:
                self._save(states, now_ms)
        return dict(p2_points(store))


def world(rules: StructureRules, cfg: EngineCfg, scale: Scale | None = None) -> World:
    repo, bend = open_repo("sqlite://"), scale or (lambda _minute: 1.0)
    seed_waves(repo, bend, first=FIRST)
    minutes = range(0, (END - T0) // MIN + 1, 5)
    points = [DvolPoint(SYMBOL, T0 + m * MIN, (40 + m % 1789 / 100) * bend(m)) for m in minutes]
    repo.upsert_dvol(points)
    return World(repo, rules, cfg)


@pytest.fixture(scope="module")
def steady(rules: StructureRules, cfg: EngineCfg) -> Iterator[World]:
    made = world(rules, cfg)
    with closing(made.repo):
        yield made


@pytest.fixture(scope="module")
def uninterrupted(steady: World) -> Points:
    return steady.play()


def hours(points: Points, name: str) -> list[int]:
    return [point.ts_ms for point in points[name]]


def test_the_sample_exercises_every_series_that_matters(uninterrupted: Points) -> None:
    """比较要有意义：五个助推因子都有值，每个整点一格，值也不是一成不变。"""
    grid = [END - n * HOUR for n in (4, 3, 2, 1, 0)]
    for name in ("F_zperp_24h", "F_zperp_7d", "F_spot_perp24", "O_dvol_pct", "V_mkt24h"):
        assert hours(uninterrupted, f"p2.booster.{name}") == grid, name
    for name in ("p2.range4h.in_range", "p2.wave.phase", "p2.trap.net_share", "p2.div.active_dir"):
        assert hours(uninterrupted, name) == grid, name
    assert len({p.value for p in uninterrupted["p2.booster.F_zperp_24h"]}) == len(grid)


@pytest.mark.parametrize(("down", "crossed"), [(ONE, 1), (THREE, 3)], ids=["1h", "3h"])
def test_an_outage_leaves_the_same_values_as_an_uninterrupted_run(
    steady: World, uninterrupted: Points, down: range, crossed: int
) -> None:
    assert sum(1 for ms in down if ms % HOUR == 0) == crossed
    assert steady.play(down) == uninterrupted


def test_an_outage_that_starts_right_after_the_hour_loses_nothing(
    steady: World, uninterrupted: Points
) -> None:
    """整点那一轮已经推进了状态，写序列之前停下：补算从更晚的时刻接着走，那一格要另算。"""
    hour = END - 2 * HOUR
    down = range(hour + MIN, hour + 25 * MIN)
    assert steady.play(down, unwritten=hour) == uninterrupted


def test_cells_already_written_are_untouched(steady: World, uninterrupted: Points) -> None:
    hour = END - 2 * HOUR
    odd: Points = {"p2.range4h.in_range": (Point(hour, hour, 0.5, None),)}
    filled = steady.play(THREE, keep=odd)
    assert odd["p2.range4h.in_range"][0] in filled["p2.range4h.in_range"]
    for name, points in uninterrupted.items():
        assert [p for p in filled.get(name, ()) if p.ts_ms != hour] == [
            p for p in points if p.ts_ms != hour
        ], name
        if name not in odd:
            assert hour not in hours(filled, name), name


@pytest.mark.parametrize("cut", [END - 3 * HOUR, END - 2 * HOUR, END - HOUR])
def test_what_happens_after_the_hour_cannot_change_its_cell(
    rules: StructureRules, cfg: EngineCfg, uninterrupted: Points, cut: int
) -> None:
    """把整点之后的价格、成交量、OI、DVOL 全改掉：那一格与更早的格一个字都不许变。"""
    first = (cut - T0) // MIN
    bent = world(rules, cfg, lambda minute: 1.0 if minute <= first else 1.35)
    with closing(bent.repo):
        filled = bent.play(THREE)
    changed = set()
    for name, points in uninterrupted.items():
        assert [p for p in filled[name] if p.ts_ms <= cut] == [
            p for p in points if p.ts_ms <= cut
        ], name
        if [p for p in filled[name] if p.ts_ms > cut] != [p for p in points if p.ts_ms > cut]:
            changed.add(name)
    assert "p2.booster.F_zperp_24h" in changed  # 之后的格确实变了：篡改是有效的
