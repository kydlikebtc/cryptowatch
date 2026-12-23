"""一条序列的回补循环：续传位置、逐页写库、推进游标。

游标表的每条序列有两行，合起来表示一段连续已回补的区间 `[起点, 进度]`：

- `<序列>`：进度，该时刻（含）之前已落库；
- `<序列>#from`：起点。没有它就分不清「2024 年以前没有数据」和「上次就是从 2024 年开始补的」。

每页先写数据、再推进游标：中断后最多重复一页，而写库按主键幂等，重复不改变结果。
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Final

from common.logging import get_logger
from research.collectors._http import SourceBlockedError
from research.collectors.base import BarSeries, HistorySource, Page, SeriesKey
from research.errors import BackfillError
from research.storage.series import Cursor, SeriesRepo

__all__ = ["ORIGIN_SUFFIX", "Filled", "Resume", "fill", "resume_at"]

_log = get_logger(__name__)

ORIGIN_SUFFIX: Final = "#from"
_PROGRESS_PAGES: Final = 25
"""每多少页打一条进度日志。"""


@dataclass(frozen=True, slots=True)
class Resume:
    """从哪里开始补。

    Attributes:
        start_ms: 本次的起点。
        origin_ms: 需要改写的区间起点；None 表示接着原来的区间往后补。
        rewind: 起点比已补的区间更早，要退回去重走。
    """

    start_ms: int
    origin_ms: int | None
    rewind: bool = False


@dataclass(frozen=True, slots=True)
class Filled:
    """一次回补的统计；`blocked` 表示来源限流 / 封禁，同来源的其余序列不要再试。"""

    rows: int
    pages: int
    from_ms: int
    to_ms: int
    error: str | None = None
    blocked: bool = False


@dataclass(frozen=True, slots=True)
class _Job:
    source: str
    series: SeriesKey
    symbol: str
    repo: SeriesRepo
    now_ms: int

    def save(self, page: Page) -> int:
        """写入一页，返回行数。"""
        if isinstance(self.series, BarSeries):
            key = self.series
            return self.repo.upsert_bars(key.venue, key.market, self.symbol, key.tf, page.bars)
        return self.repo.upsert_points(self.series.metric, self.symbol, page.points)

    def mark(self, cursor_ms: int, *, origin: bool = False) -> None:
        """改写进度（或起点）。"""
        key = self.series.key + (ORIGIN_SUFFIX if origin else "")
        self.repo.save_cursor(Cursor(self.source, key, cursor_ms, self.now_ms))


def resume_at(repo: SeriesRepo, source: str, key: str, from_ms: int) -> Resume:
    """续传位置。

    - 从没补过：从 `from_ms` 开始。
    - `from_ms` 早于已补区间的起点：退回 `from_ms` 重走；否则更早的那段永远补不上。
    - 其余取 max(进度之后, `from_ms`)；跳过一段时把起点改到 `from_ms`，以后用更早的 `from_ms`
      再跑就会退回来把那段补上。
    """
    done = repo.cursor(source, key)
    if done is None:
        return Resume(from_ms, from_ms)
    origin = repo.cursor(source, key + ORIGIN_SUFFIX)
    if origin is not None and from_ms < origin.cursor_ms:
        return Resume(from_ms, from_ms, rewind=True)
    following = done.cursor_ms + 1
    return Resume(from_ms, from_ms) if from_ms > following else Resume(following, None)


def _covered_to(page: Page) -> int | None:
    """这页之后进度该推到哪（含）；最后一页只推到末尾那行，之后的值还可能补出来。"""
    if page.next_ms is not None:
        return page.next_ms - 1
    if page.bars:
        return page.bars[-1].open_ms
    return page.points[-1].ts_ms if page.points else None


def _advance(job: _Job, page: Page, resume: Resume, *, first: bool) -> None:
    """推进游标。第一页还要改写区间起点，先后顺序保证中途崩溃也不会把没补的说成补过。"""
    covered = _covered_to(page)
    if covered is None:
        return
    if not first or resume.origin_ms is None:
        job.mark(covered)
    elif resume.rewind:
        job.mark(covered)
        job.mark(resume.origin_ms, origin=True)
    else:
        job.mark(resume.origin_ms, origin=True)
        job.mark(covered)


async def _pages(source: HistorySource, job: _Job, resume: Resume, end_ms: int) -> Filled:
    done = Filled(0, 0, resume.start_ms, resume.start_ms)
    marked = False
    cursor_ms: int | None = resume.start_ms
    while cursor_ms is not None and cursor_ms < end_ms:
        try:
            page = await source.fetch(job.symbol, job.series, cursor_ms, end_ms)
            if page.next_ms is not None and page.next_ms <= cursor_ms:
                raise BackfillError(f"翻页没有前进: 从 {cursor_ms} 到 {page.next_ms}")
        except BackfillError as exc:
            blocked = isinstance(exc, SourceBlockedError)
            return replace(done, error=str(exc), blocked=blocked)
        rows = job.save(page)
        _advance(job, page, resume, first=not marked)
        marked = marked or _covered_to(page) is not None
        cursor_ms = page.next_ms
        to_ms = end_ms if cursor_ms is None else min(cursor_ms, end_ms)
        done = replace(done, rows=done.rows + rows, pages=done.pages + 1, to_ms=to_ms)
        if done.pages % _PROGRESS_PAGES == 0:
            _log.info("backfill_progress", source=job.source, series=job.series.key,
                      pages=done.pages, rows=done.rows, at_ms=to_ms, end_ms=end_ms)  # fmt: skip
    return done


async def fill(
    source: HistorySource,
    series: SeriesKey,
    repo: SeriesRepo,
    *,
    symbol: str,
    from_ms: int,
    to_ms: int,
    now_ms: int,
) -> Filled:
    """回补一条序列；采集失败写进结果，不抛。

    Raises:
        StorageError: 写库失败（再补别的序列也没有意义）。
    """
    end_ms = min(to_ms, now_ms)
    resume = resume_at(repo, source.name, series.key, from_ms)
    _log.info("backfill_series_started", source=source.name, series=series.key, symbol=symbol,
              from_ms=from_ms, start_ms=resume.start_ms, end_ms=end_ms,
              rewind=resume.rewind)  # fmt: skip
    job = _Job(source.name, series, symbol, repo, now_ms)
    done = await _pages(source, job, resume, end_ms)
    report = _log.info if done.error is None else _log.error
    report("backfill_series_finished", source=source.name, series=series.key, rows=done.rows,
           pages=done.pages, from_ms=done.from_ms, to_ms=done.to_ms, blocked=done.blocked,
           error=done.error)  # fmt: skip
    return done
