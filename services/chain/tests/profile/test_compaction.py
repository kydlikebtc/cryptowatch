"""做市地址较早明细的日常折叠：只折该折的、可重复、可中断、与画像增量撞上不出错。"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import astuple, replace
from pathlib import Path
from typing import Any

import pytest

from chain.domain import HlFill, HlProfile
from chain.errors import StorageError
from chain.ports import ChainStore
from chain.profile import Folded, ProfileService, build_profile, fold_market_makers
from chain.storage import open_store
from chain.testing import (
    NOW_MS,
    FakeBudget,
    FakeHlInfo,
    ManualClock,
    MemoryChainStore,
    synthetic_address,
)

from .book import DAY, HOUR, MINUTE, RULES, A, Book, make_profile

TODAY = NOW_MS // DAY * DAY
CUT = (NOW_MS - 7 * DAY) // DAY * DAY
B = synthetic_address(1)


@pytest.fixture(params=["fake", "file"])
def store(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[ChainStore]:
    if request.param == "fake":
        yield MemoryChainStore()
        return
    opened = open_store(f"sqlite:///{tmp_path / 'chain.db'}")
    yield opened
    opened.close()


def _busy_book(days: int = 20, until_ms: int = NOW_MS) -> Book:
    """每小时开平一次，时赚时赔；最后一段跨过折叠点还没平。"""
    pnls = [(-1) ** i * (i % 7) for i in range(days * 24 - 2)]
    book = Book().rounds(pnls, start_ms=until_ms - days * DAY, step_ms=HOUR)
    return book.trade(3, until_ms - HOUR)


def _seed(store: ChainStore, book: Book, **profile: Any) -> None:
    store.upsert_fills(book.fills)
    store.upsert_profiles([make_profile(tag="mm", **profile)])


def _fold(store: ChainStore, now_ms: int = NOW_MS) -> Folded:
    return fold_market_makers(store, window_days=RULES.window_days, detail_days=7, now_ms=now_ms)


def _left(store: ChainStore, address: str = A) -> tuple[HlFill, ...]:
    return store.fills(address, 0, 2**62)


# ---------------------------------------------------------------- 折哪些


def test_folds_whole_days_older_than_the_detail_window(store: ChainStore) -> None:
    book = _busy_book()
    _seed(store, book)
    old = [f for f in book.fills if f.ts_ms < CUT]
    hours = {f.ts_ms // HOUR for f in old}
    assert _fold(store) == Folded(len(old), len(hours))
    assert _left(store) == tuple(sorted(set(book.fills) - set(old), key=lambda f: f.ts_ms))
    assert store.fill_history(A, 0, 2**62).folded_to_ms == CUT
    assert _fold(store) == Folded(), "没有新的整天就什么都不做"
    assert _fold(store, NOW_MS + DAY) == Folded(), "画像没更新过，明细还没取全"


def test_the_first_instant_of_the_detail_window_is_kept(store: ChainStore) -> None:
    _seed(store, Book().trade(1, CUT - 1).trade(1, CUT))
    assert _fold(store).fills_n == 1
    assert [f.ts_ms for f in _left(store)] == [CUT]


@pytest.mark.parametrize("tag", ["smart", "weak", "neutral", None])
def test_other_tags_keep_their_fills(store: ChainStore, tag: Any) -> None:
    store.upsert_fills(_busy_book().fills)
    store.upsert_profiles([make_profile(tag=tag), make_profile(window_days=7, tag=None)])
    assert _fold(store) == Folded()
    assert len(_left(store)) == len(_busy_book().fills)


def test_a_market_maker_without_fills_or_with_only_recent_ones(store: ChainStore) -> None:
    store.upsert_profiles([make_profile(tag="mm"), make_profile(B, tag="mm")])
    recent = replace(_busy_book(days=6).fills[0], address=B)
    store.upsert_fills([recent])
    assert _fold(store) == Folded()
    assert _left(store, B) == (recent,)


# ---------------------------------------------------------------- 时钟、重启、并发


@pytest.mark.parametrize(
    "stale",
    [{"cursor_ms": NOW_MS - 3 * DAY}, {"as_of_ms": NOW_MS - 3 * DAY}],
)
def test_only_the_completely_fetched_part_is_folded(
    store: ChainStore, stale: dict[str, int]
) -> None:
    """画像停在三天前：之后的明细可能还没取，按停下的时刻往回数。"""
    _seed(store, _busy_book(), **stale)
    _fold(store)
    assert store.fill_history(A, 0, 2**62).folded_to_ms == CUT - 3 * DAY


def test_a_clock_that_was_ahead_does_not_fold_recent_fills(store: ChainStore) -> None:
    """画像是在时钟快了一个月时写的；校准之后按现在的时刻算，近七天的明细要留着。"""
    ahead = NOW_MS + 30 * DAY
    _seed(store, _busy_book(), as_of_ms=ahead, cursor_ms=ahead)
    _fold(store)
    assert store.fill_history(A, 0, 2**62).folded_to_ms == CUT


def test_a_clock_that_went_back_folds_nothing(store: ChainStore) -> None:
    _seed(store, _busy_book())
    _fold(store)
    before = store.fill_history(A, 0, 2**62)
    assert _fold(store, NOW_MS - 5 * DAY) == Folded()
    assert store.fill_history(A, 0, 2**62) == before


def test_an_interrupted_run_is_finished_by_the_next_one(store: ChainStore) -> None:
    """折到第四天时写库失败：前三天已经生效，下一遍接着折，结果与一口气折完相同。"""
    whole = MemoryChainStore()
    for target in (whole, store):
        _seed(target, _busy_book())
    total = _fold(whole)
    fold, calls = store.fold_fills, 0

    def failing(*args: Any, **kwargs: Any) -> bool:
        nonlocal calls
        calls += 1
        if calls == 4:
            raise StorageError("磁盘写满")
        return fold(*args, **kwargs)

    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(store, "fold_fills", failing)
        with pytest.raises(StorageError):
            _fold(store)
    rest = _fold(store)
    assert 0 < rest.fills_n < total.fills_n
    assert store.fill_history(A, 0, 2**62) == whole.fill_history(A, 0, 2**62)


def test_one_transaction_folds_at_most_one_day(store: ChainStore) -> None:
    """积压再久也逐天折：写事务只碰一天的明细，不长时间占着写锁。"""
    _seed(store, _busy_book())
    fold, sizes = store.fold_fills, []

    def spy(*args: Any, **kwargs: Any) -> bool:
        sizes.append((kwargs["fills_n"], kwargs["to_ms"]))
        return fold(*args, **kwargs)

    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(store, "fold_fills", spy)
        total = _fold(store)
    marks = [to_ms for _, to_ms in sizes]
    assert marks == list(range(marks[0], CUT + DAY, DAY))
    assert sum(fills_n for fills_n, _ in sizes) == total.fills_n
    assert max(fills_n for fills_n, _ in sizes) == 48, "每小时两笔，一天 48 笔"


def test_fills_arriving_while_folding_are_not_lost(store: ChainStore) -> None:
    """算到一半，画像增量往同一天补写了一笔：这一遍放弃，下一遍把它一起折进去。"""
    book = _busy_book()
    late = replace(book.fills[5], tid=999_999, symbol="ETH", ts_ms=book.fills[5].ts_ms + 1)
    _seed(store, book)
    read, first = store.fill_history, True

    def racing(*args: Any) -> Any:
        nonlocal first
        history = read(*args)
        if first:
            first = False
            store.upsert_fills([late])
        return history

    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(store, "fill_history", racing)
        assert _fold(store) == Folded()
    assert _fold(store).fills_n == sum(f.ts_ms < CUT for f in book.fills) + 1
    assert any(row.symbol == "ETH" for row in store.fill_history(A, 0, 2**62).hours)


# ---------------------------------------------------------------- 与画像合起来


async def test_profiles_stay_the_same_through_daily_folding(store: ChainStore) -> None:
    """连着跑 40 天：每天增量、折叠；每一天的两份画像都与拿着全部明细算的一致，标签一个不变。"""
    rules = RULES.model_copy(update={"mm": RULES.mm.model_copy(update={"min_fills": 600})})
    start_ms = TODAY - 20 * DAY  # 整点时刻，窗口起点不需要对齐
    book = _busy_book(days=45, until_ms=start_ms + 40 * DAY)
    clock = ManualClock(start_ms)
    source = FakeHlInfo(clock, FakeBudget(clock), fills_by_address={A: book.fills})
    service = ProfileService(info=source, store=store, rules=rules, clock=clock)
    tags = set()
    for _ in range(40):
        now = clock.now_ms()
        for profile in await service.refresh(A):
            want = _from_all_fills(book, now, profile.window_days, rules)
            assert _rounded(profile) == _rounded(want)
            tags.add(profile.tag)
        fold_market_makers(store, window_days=30, detail_days=7, now_ms=now)
        clock.advance(DAY)
    assert tags == {"neutral", "mm", None}
    assert len(_left(store)) < 9 * 48, "明细只剩最近几天的"


def _from_all_fills(book: Book, now_ms: int, days: int, rules: Any) -> HlProfile:
    loaded = [f for f in book.fills if now_ms - 30 * DAY <= f.ts_ms < now_ms]
    return build_profile(
        A, loaded, window_days=days, as_of_ms=now_ms, cursor_ms=now_ms, rules=rules
    )


def _rounded(profile: HlProfile) -> list[object]:
    return [round(v, 6) if isinstance(v, float) else v for v in astuple(profile)]


async def test_a_folded_address_is_measured_up_to_the_last_whole_hour(store: ChainStore) -> None:
    """汇总切不开：截止时刻退到整点，窗口起点也就是整点，与拿着全部明细算的一样；游标不退。"""
    now = NOW_MS + 47 * MINUTE
    book = _busy_book(days=45, until_ms=now + 2 * DAY)
    clock = ManualClock(now)
    source = FakeHlInfo(clock, FakeBudget(clock), fills_by_address={A: book.fills})
    service = ProfileService(info=source, store=store, rules=RULES, clock=clock)
    plain, _ = await service.refresh(A)
    assert (plain.as_of_ms, plain.cursor_ms) == (now, now), "没折过的照旧截止到现在"
    store.upsert_profiles([replace(plain, tag="mm")])
    fold_market_makers(store, window_days=30, detail_days=7, now_ms=now)
    clock.advance(DAY)
    for profile in await service.refresh(A):
        assert (profile.as_of_ms, profile.cursor_ms) == (NOW_MS + DAY, now + DAY)
        want = _from_all_fills(book, NOW_MS + DAY, profile.window_days, RULES)
        assert _rounded(profile) == _rounded(replace(want, cursor_ms=now + DAY))


async def test_refetching_the_whole_window_does_not_count_twice(store: ChainStore) -> None:
    """画像那一行丢了，整个 30 天重取：折过的时段不再收明细。"""
    book = _busy_book()
    _seed(store, book)
    _fold(store)
    clock = ManualClock(NOW_MS)
    source = FakeHlInfo(clock, FakeBudget(clock), fills_by_address={A: book.fills})
    service = ProfileService(info=source, store=store, rules=RULES, clock=clock)
    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(store, "profiles", lambda *_: ())
        long, _ = await service.refresh(A)
    assert _rounded(long) == _rounded(_from_all_fills(book, NOW_MS, 30, RULES))
