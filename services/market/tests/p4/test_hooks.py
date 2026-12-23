"""`P4Runtime`：任何一部分失败都不外泄；补丁与新增块按契约把关；没发成的新增块会重发。"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

import pytest
from pydantic import BaseModel

from contract import BLOCK_SPECS, samples
from market.p4.api import CycleCtx, JobResult, P4Deps, P4Job, P4Source
from market.p4.hooks import Feed, P4Runtime
from market.p4.scheduler import SourceScheduler, Timing
from quant.series import SeriesReader

from .helpers import MIN, T0, FakeJob, FakeSource

BOOM = RuntimeError("坏了")
RANGE, PIVOTS = samples.build_range_block(), samples.build_pivots_block()
SCORE, STATS = samples.build_score_block(), samples.build_sentinel_stats_block()


def runtime(
    *jobs: P4Job, feeds: Sequence[tuple[str, Feed]] = (), sources: Sequence[P4Source] = (),
    make_deps: Callable[[int], P4Deps] | None = None,
) -> P4Runtime:  # fmt: skip
    deps: Any = P4Deps(None, None, None, None, None)  # type: ignore[arg-type]
    return P4Runtime(
        scheduler=SourceScheduler(sources, Timing(0.05, 60, 0)),
        feeds=feeds,
        jobs=jobs,
        make_deps=make_deps or (lambda now_ms: deps),
    )


def ctx(now_ms: int = T0, **blocks: BaseModel) -> CycleCtx:
    return CycleCtx(now_ms, blocks or {"range": RANGE, "pivots": PIVOTS})


def raiser(*_: object) -> Any:
    raise BOOM


# ---------------------------------------------------------------- 失败隔离
def test_fakes_satisfy_the_protocols() -> None:
    assert isinstance(FakeJob("j"), P4Job)
    assert isinstance(FakeSource("s"), P4Source)


def test_a_failing_job_only_loses_itself() -> None:
    late = FakeJob("late", JobResult(extra={"score": SCORE}))
    out = runtime(
        FakeJob("due", due_error=BOOM), FakeJob("run", run_error=BOOM), late
    ).on_cycle(ctx())  # fmt: skip
    assert out.failed == ("due", "run")
    assert set(out.extra) == {"score"}


def test_a_failing_feed_does_not_stop_later_feeds_or_jobs() -> None:
    ran: list[str] = []

    def bad(ctx: CycleCtx, reader: SeriesReader) -> int:
        raise BOOM

    def good(ctx: CycleCtx, reader: SeriesReader) -> int:
        ran.append("good")
        return 3

    job = FakeJob("job")
    out = runtime(job, feeds=(("bad", bad), ("good", good))).on_cycle(ctx())
    assert out.failed == ("bad",)
    assert ran == ["good"]
    assert len(job.seen) == 1


def test_when_dependencies_cannot_be_built_the_whole_round_is_dropped_quietly() -> None:
    out = runtime(FakeJob("job"), make_deps=raiser).on_cycle(ctx())
    assert out.failed == ("p4",)
    assert (dict(out.patched), dict(out.extra)) == ({}, {})


async def test_collect_never_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    source = FakeSource("s", error=BOOM)
    p4 = runtime(sources=(source,))
    await p4.collect(T0)
    assert source.calls == [T0]
    monkeypatch.setattr(SourceScheduler, "collect", raiser)
    await p4.collect(T0 + MIN)  # 连调度器自己坏了也不外泄


# ---------------------------------------------------------------- 补丁与新增块
def test_a_job_that_is_not_due_is_skipped() -> None:
    job = FakeJob("job", is_due=False)
    out = runtime(job).on_cycle(ctx())
    assert job.seen == []
    assert out.failed == ()


def test_later_jobs_see_earlier_patches_and_every_round_starts_fresh() -> None:
    first = RANGE.model_copy(update={"rule_version": "p4-first"})
    patcher = FakeJob("a", JobResult(patched={"range": first}))
    watcher = FakeJob("b")
    p4 = runtime(patcher, watcher)
    original = ctx()
    out = p4.on_cycle(original)
    assert out.patched["range"] == first
    assert watcher.seen[0].blocks["range"] == first
    assert original.blocks["range"] is RANGE  # 传进来的上下文不被改动
    patcher.is_due = False
    assert dict(p4.on_cycle(ctx(T0 + MIN)).patched) == {}  # 补丁不会留到下一轮
    assert watcher.seen[1].blocks["range"] is RANGE


def test_a_patch_for_a_block_not_published_this_round_is_ignored() -> None:
    job = FakeJob("a", JobResult(patched={"pivots": PIVOTS}))
    out = runtime(job).on_cycle(ctx(range=RANGE))
    assert (dict(out.patched), out.failed) == ({}, ())


@pytest.mark.parametrize(
    "result",
    [
        JobResult(patched={"market": samples.build_market_block()}),  # 不许动 P1 的行情块
        JobResult(extra={"range": RANGE}),  # 已有的块不能当新增块发
        JobResult(patched={"range": PIVOTS}),  # 类型对不上
        JobResult(patched={"range": RANGE.model_copy(update={"range_4h": "坏"})}),  # 内容不合法
        JobResult(extra={"score": STATS}),
        JobResult(cadences={"score": 60}),  # 有周期没有块
        JobResult(extra={"score": SCORE}, cadences={"score": 0}),
        JobResult(extra={"score": SCORE}, cadences={"score": True}),
        JobResult(patched={"range": RANGE}, extra={"score": STATS}),  # 一项不合规，整份作废
    ],
)
@pytest.mark.filterwarnings("ignore:Pydantic serializer")
def test_an_invalid_result_is_dropped_whole(result: JobResult) -> None:
    out = runtime(FakeJob("bad", result)).on_cycle(ctx())
    assert out.failed == ("bad",)
    assert (dict(out.patched), dict(out.extra), dict(out.cadences)) == ({}, {}, {})


def test_extra_blocks_carry_a_cadence() -> None:
    result = JobResult(extra={"score": SCORE, "sentinel_stats": STATS}, cadences={"score": 600})
    out = runtime(FakeJob("a", result)).on_cycle(ctx())
    default = BLOCK_SPECS["sentinel_stats"].default_cadence_s
    assert dict(out.cadences) == {"score": 600, "sentinel_stats": default}


# ---------------------------------------------------------------- 新增块的重发
def test_unpublished_extras_are_resent_until_they_go_out() -> None:
    job = FakeJob("a", JobResult(extra={"score": SCORE}, cadences={"score": 600}))
    p4 = runtime(job)
    assert set(p4.on_cycle(ctx()).extra) == {"score"}
    p4.after_publish(False)
    job.is_due = False
    again = p4.on_cycle(ctx(T0 + MIN))
    assert again.extra["score"] == SCORE
    assert again.cadences["score"] == 600
    p4.after_publish(True)
    assert dict(p4.on_cycle(ctx(T0 + 2 * MIN)).extra) == {}


def test_a_newer_extra_replaces_the_unsent_one() -> None:
    newer = SCORE.model_copy(update={"rule_version": "newer"})
    queue = [SCORE, newer]
    p4 = runtime(FakeJob("a", lambda c, d: JobResult(extra={"score": queue.pop(0)})))
    p4.on_cycle(ctx())
    p4.after_publish(False)
    assert p4.on_cycle(ctx(T0 + MIN)).extra["score"] == newer


# ---------------------------------------------------------------- 健康与收尾
async def test_health_and_close_cover_all_sources() -> None:
    source = FakeSource("s")
    p4 = runtime(sources=(source,))
    assert [item.source for item in p4.health()] == ["s"]
    await p4.aclose()
    assert source.closed == 1
