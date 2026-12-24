"""归档仓储：内容不变不新增、按块限频、取「不晚于 at 的最近一份」、出错时统一成 ArchiveError。"""

from __future__ import annotations

import logging
import os
import sqlite3
import zlib
from collections.abc import Iterator
from pathlib import Path

import pytest

from relay.archive.store import ArchiveError, ArchiveStore, Merge, RecordOutcome
from relay.testing import START_MS

from .archive_sample import MINUTE_MS, db_path, fill, make_block, record, rows, write_locked

STEP = 300_000


@pytest.fixture
def store(tmp_path: Path) -> Iterator[ArchiveStore]:
    opened = ArchiveStore(f"sqlite:///{db_path(tmp_path)}")
    yield opened
    opened.close()


# ---------------------------------------------------------------- 表与写入


def test_table_matches_the_spec(store: ArchiveStore, tmp_path: Path) -> None:
    block = make_block(content="甲", received_ms=START_MS + 700)
    assert record(store, block) is RecordOutcome.STORED
    with sqlite3.connect(db_path(tmp_path)) as conn:
        columns = conn.execute("PRAGMA table_info(block_history)").fetchall()
        row = conn.execute("SELECT * FROM block_history").fetchone()
        mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
    conn.close()
    assert [c[1] for c in columns] == [
        "block",
        "generated_ms",
        "content_hash",
        "schema_version",
        "received_ms",
        "last_seen_ms",
        "body",
    ]
    assert [c[1] for c in columns if c[5]] == ["block", "generated_ms"]  # 主键
    assert row[:6] == (
        "market",
        START_MS,
        block.content_hash,
        "market-1.0",
        START_MS + 700,
        START_MS,
    )
    assert zlib.decompress(row[6]) == block.body
    assert mode == "wal"


def test_same_content_only_moves_last_seen(store: ArchiveStore, tmp_path: Path) -> None:
    assert record(store, make_block(at_ms=START_MS)) is RecordOutcome.STORED
    for n in (1, 2, 3):
        later = make_block(at_ms=START_MS + n * MINUTE_MS)
        assert record(store, later) is RecordOutcome.UNCHANGED
    assert rows(db_path(tmp_path)) == [(START_MS, START_MS + 3 * MINUTE_MS)]
    # 同一份原样再来一次、或迟到的旧份，都不会把 last_seen 往回拨。
    assert record(store, make_block(at_ms=START_MS + MINUTE_MS)) is RecordOutcome.UNCHANGED
    assert rows(db_path(tmp_path)) == [(START_MS, START_MS + 3 * MINUTE_MS)]


def test_changed_content_adds_a_row_and_reverting_adds_another(
    store: ArchiveStore, tmp_path: Path
) -> None:
    for n, content in enumerate(("a", "b", "a")):
        block = make_block(at_ms=START_MS + n * MINUTE_MS, content=content)
        assert record(store, block) is RecordOutcome.STORED
    assert [t for t, _ in rows(db_path(tmp_path))] == [
        START_MS,
        START_MS + MINUTE_MS,
        START_MS + 2 * MINUTE_MS,
    ]


def test_blocks_do_not_affect_each_other(store: ArchiveStore, tmp_path: Path) -> None:
    record(store, make_block("market"))
    assert record(store, make_block("range")) is RecordOutcome.STORED
    assert len(rows(db_path(tmp_path), "range")) == 1
    assert store.block_names() == ("market", "range")


def test_same_slot_with_new_content_keeps_the_latest(store: ArchiveStore, tmp_path: Path) -> None:
    """同一生成时刻推了两份不同内容：主键相同，留后一份（用户最后看到的）。"""
    record(store, make_block(content="old"))
    assert record(store, make_block(content="new")) is RecordOutcome.REPLACED
    assert len(rows(db_path(tmp_path))) == 1
    found = store.snapshot_at("market", START_MS)
    assert found is not None
    assert b'"new"' in found.body


def test_a_late_older_block_is_filed_at_its_own_time(store: ArchiveStore, tmp_path: Path) -> None:
    fill(store, "market", (START_MS, START_MS + 2 * MINUTE_MS))
    late = make_block(at_ms=START_MS + MINUTE_MS, content="late")
    assert record(store, late) is RecordOutcome.STORED
    assert [t for t, _ in rows(db_path(tmp_path))] == [START_MS + n * MINUTE_MS for n in range(3)]


# ---------------------------------------------------------------- 限频


def test_min_gap_spaces_rows_and_still_marks_the_block_alive(
    store: ArchiveStore, tmp_path: Path
) -> None:
    outcomes = [
        record(store, make_block("panorama", START_MS + n * MINUTE_MS, f"v{n}"), STEP)
        for n in range(11)
    ]
    assert outcomes.count(RecordOutcome.STORED) == 3
    assert outcomes.count(RecordOutcome.THROTTLED) == 8
    kept = rows(db_path(tmp_path), "panorama")
    # last_seen 跟着没存的那几份走：否则回放到 +4 分钟会误报「数据过期」。
    assert kept == [
        (START_MS, START_MS + 4 * MINUTE_MS),
        (START_MS + 5 * MINUTE_MS, START_MS + 9 * MINUTE_MS),
        (START_MS + 10 * MINUTE_MS, START_MS + 10 * MINUTE_MS),
    ]


def test_min_gap_also_looks_at_the_next_row(store: ArchiveStore, tmp_path: Path) -> None:
    """迟到的旧份夹在两行之间，也不能让相邻两行挤到一起。"""
    fill(store, "panorama", (START_MS, START_MS + 2 * STEP))
    crowding_next = make_block("panorama", START_MS + 2 * STEP - MINUTE_MS, "late")
    assert record(store, crowding_next, STEP) is RecordOutcome.THROTTLED
    before_first = make_block("panorama", START_MS - MINUTE_MS, "early")
    assert record(store, before_first, STEP) is RecordOutcome.THROTTLED
    in_the_middle = make_block("panorama", START_MS + STEP, "mid")
    assert record(store, in_the_middle, STEP) is RecordOutcome.STORED
    assert len(rows(db_path(tmp_path), "panorama")) == 3


# ---------------------------------------------------------------- 读取


def test_snapshot_at_returns_the_nearest_not_later(store: ArchiveStore) -> None:
    fill(store, "market", (START_MS, START_MS + MINUTE_MS))
    assert store.snapshot_at("market", START_MS - 1) is None
    assert store.snapshot_at("nothing", START_MS) is None
    for at_ms, expected in (
        (START_MS, START_MS),
        (START_MS + MINUTE_MS - 1, START_MS),
        (START_MS + MINUTE_MS, START_MS + MINUTE_MS),
        (START_MS + 99 * MINUTE_MS, START_MS + MINUTE_MS),
    ):
        found = store.snapshot_at("market", at_ms)
        assert found is not None
        assert found.generated_ms == expected
        assert found.body == make_block(at_ms=expected, content=f"market@{expected}").body


def test_spans_are_clipped_to_the_allowed_range(store: ArchiveStore) -> None:
    fill(store, "market", tuple(START_MS + n * MINUTE_MS for n in range(5)))
    record(store, make_block("macro", START_MS, "m"))
    record(store, make_block("macro", START_MS + 10 * MINUTE_MS, "m"))
    names = ("macro", "market", "range")
    everything = {s.name: s for s in store.spans(names, since_ms=0)}
    assert set(everything) == {"macro", "market"}
    market = everything["market"]
    assert (market.first_ms, market.last_ms, market.count) == (
        START_MS,
        START_MS + 4 * MINUTE_MS,
        5,
    )
    cutoff = START_MS + 3 * MINUTE_MS + 1
    clipped = {s.name: s for s in store.spans(names, since_ms=cutoff)}
    assert (clipped["market"].first_ms, clipped["market"].count) == (START_MS + 4 * MINUTE_MS, 1)
    # 起点之前生成、但起点之后仍是当前内容的那份也算可回看，起点记成允许范围的边界。
    macro = clipped["macro"]
    assert (macro.first_ms, macro.last_ms, macro.count) == (
        cutoff,
        START_MS + 10 * MINUTE_MS,
        1,
    )
    assert store.spans(names, since_ms=START_MS + 11 * MINUTE_MS) == ()


# ---------------------------------------------------------------- 抽稀用的原语


def test_merge_folds_last_seen_into_the_kept_row(store: ArchiveStore, tmp_path: Path) -> None:
    fill(store, "market", tuple(START_MS + n * MINUTE_MS for n in range(3)))
    last = START_MS + 2 * MINUTE_MS
    record(store, make_block(at_ms=last + 30_000, content=f"market@{last}"))
    assert store.times("market", START_MS, last) == (START_MS, START_MS + MINUTE_MS)
    removed = store.merge("market", (Merge(START_MS, (START_MS + MINUTE_MS, last)),))
    assert removed == 2
    assert rows(db_path(tmp_path)) == [(START_MS, last + 30_000)]


def test_expire_goes_by_last_seen_and_in_batches(store: ArchiveStore, tmp_path: Path) -> None:
    fill(store, "market", tuple(START_MS + n * MINUTE_MS for n in range(4)))
    record(store, make_block("macro", START_MS, "m"))
    record(store, make_block("macro", START_MS + 9 * MINUTE_MS, "m"))
    cutoff = START_MS + 3 * MINUTE_MS
    assert store.expire("market", cutoff, limit=2) == 2
    assert store.expire("market", cutoff, limit=2) == 1
    assert store.expire("market", cutoff, limit=2) == 0
    assert [t for t, _ in rows(db_path(tmp_path))] == [cutoff]
    # 很久没变、但一直还在用的内容不能删。
    assert store.expire("macro", cutoff, limit=2) == 0


# ---------------------------------------------------------------- 出错


def test_unusable_path_raises_archive_error_and_recovers(tmp_path: Path) -> None:
    blocker = tmp_path / "blocked"
    blocker.write_text("这里是个文件，不是目录", encoding="utf-8")
    store = ArchiveStore(f"sqlite:///{blocker / 'archive.db'}")  # 构造时不碰磁盘
    with pytest.raises(ArchiveError):
        record(store, make_block())
    with pytest.raises(ArchiveError):
        store.snapshot_at("market", START_MS)
    blocker.unlink()  # 故障排除后不用重启
    assert record(store, make_block()) is RecordOutcome.STORED
    store.close()


def test_corrupt_body_raises_archive_error(store: ArchiveStore, tmp_path: Path) -> None:
    record(store, make_block())
    with sqlite3.connect(db_path(tmp_path)) as conn:
        conn.execute("UPDATE block_history SET body = x'00'")
    conn.close()
    with pytest.raises(ArchiveError):
        store.snapshot_at("market", START_MS)


def test_malformed_url_is_reported_at_once() -> None:
    with pytest.raises(ArchiveError):
        ArchiveStore("这不是数据库地址")


# ---------------------------------------------------------------- 文件只读


@pytest.mark.skipif(os.geteuid() == 0, reason="root 不受文件权限限制，测不出来")
def test_read_only_file_is_reported_and_recovers_without_a_restart(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """归档库写不进：明说原因、照样能回看；属主改对之后不用重启就恢复归档。"""
    caplog.set_level(logging.INFO)
    path = db_path(tmp_path)
    first = ArchiveStore(f"sqlite:///{path}")
    record(first, make_block())
    first.close()
    path.chmod(0o444)
    caplog.clear()

    store = ArchiveStore(f"sqlite:///{path}")
    later = make_block(at_ms=START_MS + MINUTE_MS, content="b")
    try:
        assert store.snapshot_at("market", START_MS) is not None
        for _ in range(3):
            with pytest.raises(ArchiveError, match="属主/权限"):
                record(store, later)
        events = [r.getMessage() for r in caplog.records]
        assert events.count("archive_not_writable") == 1
        assert "archive_ready" not in events

        for item in tmp_path.glob("archive.db*"):
            item.chmod(0o644)
        assert record(store, later) is RecordOutcome.STORED
        assert "archive_ready" in [r.getMessage() for r in caplog.records]
    finally:
        store.close()


@pytest.mark.skipif(os.geteuid() == 0, reason="root 不受文件权限限制，测不出来")
def test_unwritable_archive_can_simply_be_deleted(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """归档可丢失：写不进时直接删掉文件，下一次写入就该重新建表、接着归档，不用重启。"""
    path = db_path(tmp_path)
    first = ArchiveStore(f"sqlite:///{path}")
    record(first, make_block())
    first.close()
    path.chmod(0o444)
    caplog.set_level(logging.INFO)

    store = ArchiveStore(f"sqlite:///{path}")
    later = make_block(at_ms=START_MS + MINUTE_MS, content="b")
    try:
        with pytest.raises(ArchiveError, match="属主/权限"):
            record(store, later)
        for item in tmp_path.glob("archive.db*"):
            item.unlink()
        assert record(store, later) is RecordOutcome.STORED
        assert store.block_names() == ("market",)
    finally:
        store.close()


def test_archive_deleted_behind_an_idle_store_recovers_by_itself(tmp_path: Path) -> None:
    """建表过后连接都已放掉、文件又被删：新连接会建出一个空库，报「没有这张表」，不能就此卡死。"""
    store = ArchiveStore(f"sqlite:///{db_path(tmp_path)}")
    later = make_block(at_ms=START_MS + MINUTE_MS, content="b")
    try:
        record(store, make_block())
        store.close()  # 只是放掉连接，之后还能接着用
        for item in tmp_path.glob("archive.db*"):
            item.unlink()
        with pytest.raises(ArchiveError, match="no such table"):
            record(store, later)
        assert record(store, later) is RecordOutcome.STORED
    finally:
        store.close()


@pytest.mark.skipif(os.geteuid() == 0, reason="root 不受文件权限限制，测不出来")
def test_unreadable_archive_is_reported_once_with_the_owner(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """连读都读不了（属主是 root 的 0600）时建表就失败：同样要留下带属主信息的那一条日志。"""
    caplog.set_level(logging.INFO)
    path = db_path(tmp_path)
    first = ArchiveStore(f"sqlite:///{path}")
    record(first, make_block())
    first.close()
    path.chmod(0)
    caplog.clear()

    store = ArchiveStore(f"sqlite:///{path}")
    later = make_block(at_ms=START_MS + MINUTE_MS, content="b")
    try:
        for _ in range(3):
            with pytest.raises(ArchiveError, match="属主/权限"):
                record(store, later)
        (event,) = [r for r in caplog.records if r.getMessage() == "archive_not_writable"]
        assert vars(event)["ctx"]["files"]["archive.db"] == f"uid={os.geteuid()} mode=0o0"
        path.chmod(0o644)
        assert record(store, later) is RecordOutcome.STORED
        assert caplog.records[-1].getMessage() == "archive_ready"
    finally:
        store.close()


def test_locked_archive_is_not_reported_as_unwritable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr("relay.archive.store._BUSY_TIMEOUT_MS", 50)
    caplog.set_level(logging.INFO)
    path = db_path(tmp_path)
    first = ArchiveStore(f"sqlite:///{path}")
    record(first, make_block())
    first.close()
    caplog.clear()

    store = ArchiveStore(f"sqlite:///{path}")
    try:
        with write_locked(path):
            assert store.snapshot_at("market", START_MS) is not None
            with pytest.raises(ArchiveError) as info:
                record(store, make_block(at_ms=START_MS + MINUTE_MS, content="b"))
        assert "权限" not in str(info.value)
        assert "archive_not_writable" not in [r.getMessage() for r in caplog.records]
    finally:
        store.close()
