"""`p4_kv` 的 `sentinel.context`：链上服务直接读行情库里的这个键，形状由这里守住。"""

from __future__ import annotations

import json
import logging
from dataclasses import replace
from typing import Any

import pytest

from market.p4.storage import P4Store, open_p4_store
from market.rules.structure_model import StructureRules
from market.runtime.barcache import BarCache
from market.runtime.p2.bootstrap import Bootstrap
from market.runtime.p2.context_note import CONTEXT_KEY, ContextNote
from market.runtime.p2.live import LiveFrames, LiveParams
from market.runtime.p2.pipeline import P2Inputs, P2Pipeline
from market.runtime.p2.runner import Runner
from market.runtime.tuning import Tuning
from market.sentinel.types import EngineCfg
from market.storage import StorageError
from market.storage.repo import MarketRepo

from .p2_fakes import DAY, HOUR, MIN, T0, FakeCalcs, seed_bars

MODULE = "market.runtime.p2.context_note"
NOW = T0 + 2 * DAY


def named(caplog: pytest.LogCaptureFixture, event: str) -> list[Any]:
    return [r for r in caplog.records if r.name == MODULE and event in r.getMessage()]


def stored(repo: MarketRepo) -> list[tuple[str, str, int]]:
    """像对方那样用原生 SQL 读，不经过 P4 的仓储类。"""
    sql = "SELECT key, value, updated_ms FROM p4_kv WHERE key = 'sentinel.context'"
    rows = repo._db.read("test", lambda conn: conn.exec_driver_sql(sql).all())
    return [(row[0], row[1], row[2]) for row in rows]


def build(
    repo: MarketRepo, rules: StructureRules, cfg: EngineCfg, fake: FakeCalcs, **changes: Any
) -> P2Pipeline:
    calcs = replace(fake.calcs(), **changes)
    params = LiveParams(
        perp_start_ms=lambda now_ms: now_ms - 30 * DAY, side_window_days=45,
        htf_limits={"1d": 400, "1w": 200}, dvol_stale_ms=HOUR,
    )  # fmt: skip
    return P2Pipeline(
        Runner(calcs, rules, cfg, "BTC"), repo,
        LiveFrames(repo, rules, "BTC", BarCache(repo), params),
    )  # fmt: skip


@pytest.fixture
def live(
    repo: MarketRepo, structure_rules: StructureRules, sentinel_cfg: EngineCfg, fake: FakeCalcs
) -> P2Pipeline:
    open_p4_store(repo, "BTC", T0)
    seed_bars(repo, 2 * 1440)
    pipeline = build(repo, structure_rules, sentinel_cfg, fake)
    restored = Bootstrap(pipeline.runner, repo, Tuning()).restore(NOW)
    assert restored is not None
    pipeline.adopt(restored)
    return pipeline


def test_the_key_and_the_value_keep_their_shape(repo: MarketRepo) -> None:
    """键名、列名、两个字段、它们的类型：改了任何一样，链上服务就读不到这句话。"""
    assert CONTEXT_KEY == "sentinel.context"
    open_p4_store(repo, "BTC", T0)
    note = ContextNote(repo, "BTC")

    note.write(NOW, "4H 箱体内，现价在价值区上方")
    ((key, value, updated_ms),) = stored(repo)
    assert (key, updated_ms) == ("sentinel.context", NOW)
    assert json.loads(value) == {"ts_ms": NOW, "line": "4H 箱体内，现价在价值区上方"}
    assert list(json.loads(value)) == ["ts_ms", "line"]

    note.write(NOW + MIN, None)
    ((_, value, _),) = stored(repo)  # 覆盖同一行，不越积越多
    assert value == f'{{"ts_ms":{NOW + MIN},"line":null}}'


def test_every_round_writes_the_line_its_events_carry(live: P2Pipeline, repo: MarketRepo) -> None:
    result = live.run(P2Inputs(NOW, 97_000.0))
    block: Any = result.blocks["range"]
    ((_, value, _),) = stored(repo)
    assert json.loads(value) == {"ts_ms": NOW, "line": f"4H poc={block.range_4h.poc}"}
    live.run(P2Inputs(NOW + MIN, 97_000.0))
    ((_, value, updated_ms),) = stored(repo)
    assert (json.loads(value)["ts_ms"], updated_ms) == (NOW + MIN, NOW + MIN)


def test_no_box_this_round_is_written_as_null(
    live: P2Pipeline, repo: MarketRepo, fake: FakeCalcs
) -> None:
    """这一轮没算出箱体时如实写 null，不拿上一轮的句子配新的时刻。"""
    live.run(P2Inputs(NOW, 97_000.0))
    fake.broken.add("advance:4h")
    result = live.run(P2Inputs(NOW + MIN, 97_000.0))
    assert "range" not in result.blocks
    ((_, value, _),) = stored(repo)
    assert json.loads(value) == {"ts_ms": NOW + MIN, "line": None}


def test_nothing_is_written_while_the_state_is_being_rebuilt(
    repo: MarketRepo, structure_rules: StructureRules, sentinel_cfg: EngineCfg, fake: FakeCalcs
) -> None:
    open_p4_store(repo, "BTC", T0)
    ContextNote(repo, "BTC").write(T0, "停机前的那一句")
    pipeline = build(repo, structure_rules, sentinel_cfg, fake)
    assert pipeline.run(P2Inputs(NOW, 97_000.0)).skipped
    ((_, value, _),) = stored(repo)
    assert json.loads(value)["ts_ms"] == T0  # 停机不清空：过没过期由读的一方按时刻判断


def test_a_failed_write_is_logged_once_and_never_costs_the_round(
    live: P2Pipeline, repo: MarketRepo, monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    def locked(*args: Any) -> Any:
        raise StorageError("库被锁住了")

    with monkeypatch.context() as patch, caplog.at_level(logging.INFO, logger=MODULE):
        patch.setattr(P4Store, "kv_set", locked)
        for minute in range(3):
            result = live.run(P2Inputs(NOW + minute * MIN, 97_000.0))
            assert result.failed == ()
            assert set(result.blocks) == {"range", "pivots", "sentinels"}
    assert stored(repo) == []
    assert len(named(caplog, "sentinel_context_note_failed")) == 1  # 一直写不成只说一次
    with caplog.at_level(logging.INFO, logger=MODULE):
        live.run(P2Inputs(NOW + 4 * MIN, 97_000.0))
    assert len(stored(repo)) == 1
    assert len(named(caplog, "sentinel_context_note_recovered")) == 1


def test_a_broken_sentence_never_costs_the_round(
    repo: MarketRepo, structure_rules: StructureRules, sentinel_cfg: EngineCfg, fake: FakeCalcs
) -> None:
    """句子本身拼不出来：块照常发布，写 null。"""
    open_p4_store(repo, "BTC", T0)
    seed_bars(repo, 2 * 1440)

    def broken(snapshot: Any) -> str | None:
        raise RuntimeError("拼不出来")

    pipeline = build(repo, structure_rules, sentinel_cfg, fake)
    restored = Bootstrap(pipeline.runner, repo, Tuning()).restore(NOW)
    assert restored is not None
    pipeline.adopt(restored)
    pipeline.runner.calcs = replace(pipeline.runner.calcs, context_line=broken)
    result = pipeline.run(P2Inputs(NOW, 97_000.0))
    assert set(result.blocks) == {"range", "pivots", "sentinels"}
    ((_, value, _),) = stored(repo)
    assert json.loads(value) == {"ts_ms": NOW, "line": None}


def test_without_the_table_it_waits_quietly(
    repo: MarketRepo, caplog: pytest.LogCaptureFixture
) -> None:
    """P4 没启用时这张表不存在：不写、不报错；表建好之后自己接上。"""
    note = ContextNote(repo, "BTC")
    with caplog.at_level(logging.INFO, logger=MODULE):
        note.write(NOW, "一句话")
    assert named(caplog, "sentinel_context_note_failed") == []
    open_p4_store(repo, "BTC", T0)
    note.write(NOW, "一句话")
    assert len(stored(repo)) == 1
    ContextNote(object(), "BTC").write(NOW, "一句话")  # type: ignore[arg-type]  # 测试里的替身存储
