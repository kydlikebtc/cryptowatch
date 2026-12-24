"""数据健康：块、数据源、SSE、写入口计数、归档体量。"""

from __future__ import annotations

import json
import sqlite3
import threading
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx
import pytest

from contract import BLOCK_SPECS, build_envelope, dump_envelope, parse_envelope
from relay.admin import build
from relay.admin.archivestats import read_archive_stats
from relay.admin.limits import DEFAULT_LIMITS
from relay.archive.store import ArchiveStore
from relay.blocks import StoredBlock
from relay.broadcast import Broadcaster
from relay.runtime import Runtime, build_runtime
from relay.testing import MutableClock, SettingsFactory, fixture_bytes, push_block, push_price

HEALTH = "/admin/api/health"


def _by_name(body: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {row["name"]: row for row in body["blocks"]}


def _restamped(name: str, generated_ms: int, cadence_s: int = 60) -> bytes:
    envelope = parse_envelope(name, fixture_bytes(name))
    return dump_envelope(
        build_envelope(name, envelope.payload, generated_ms=generated_ms, cadence_s=cadence_s)
    )


async def test_every_registered_block_has_a_row(
    admin: httpx.AsyncClient, ingest_client: httpx.AsyncClient, clock: MutableClock
) -> None:
    received = clock.now_ms()
    body = _restamped("market", received - 5_000)
    assert (await push_block(ingest_client, clock, "market", body)).status_code == 200
    clock.advance(s=85)

    health = (await admin.get(HEALTH)).json()
    assert health["now_ms"] == clock.now_ms()
    rows = _by_name(health)
    assert list(rows) == list(BLOCK_SPECS)
    envelope = json.loads(body)
    assert rows["market"] == {
        "name": "market",
        "present": True,
        "schema_version": "market-1.0",
        "generated_ms": received - 5_000,
        "received_ms": received,
        "cadence_s": 60,
        "age_ms": 90_000,
        "lag_ratio": 1.5,
        "content_hash": envelope["content_hash"],
        "bytes": len(body),
    }
    missing = rows["core"]
    assert missing["present"] is False
    assert missing["cadence_s"] == BLOCK_SPECS["core"].default_cadence_s
    assert [missing[k] for k in ("generated_ms", "received_ms", "age_ms", "lag_ratio")] == [
        None
    ] * 4


async def test_sources_come_from_every_block_that_reports_them(
    admin: httpx.AsyncClient, ingest_client: httpx.AsyncClient, clock: MutableClock
) -> None:
    for name in ("core", "market", "options"):
        assert (await push_block(ingest_client, clock, name)).status_code == 200
    sources = (await admin.get(HEALTH)).json()["sources"]
    expected = [
        {"block": name, **source}
        for name in ("core", "market")
        for source in json.loads(fixture_bytes(name))["payload"]["data_health"]
    ]
    assert sources == expected
    assert expected  # 样例里确实有数据源


async def test_ingest_counters_and_streams(
    admin: httpx.AsyncClient,
    runtime: Runtime,
    ingest_client: httpx.AsyncClient,
    clock: MutableClock,
) -> None:
    await push_block(ingest_client, clock, "core")
    await push_block(ingest_client, clock, "core")
    await push_price(ingest_client, clock)
    await ingest_client.post("/ingest/blocks/core", content=b"{}")
    await ingest_client.post("/ingest/blocks/nope", content=b"{}")
    await ingest_client.post("/ingest/blocks/core", content=b"{}")
    subscription = runtime.broadcaster.subscribe("session:1")

    health = (await admin.get(HEALTH)).json()
    assert health["sse"] == {"streams": 1, "max_streams": runtime.settings.sse_max_subscribers}
    assert health["ingest"] == {
        "window_min": 60,
        "since_ms": clock.now_ms(),
        "accepted": [{"block": "core", "count": 2}, {"block": "price", "count": 1}],
        "rejected": [
            {"status": 401, "error": "bad_signature", "count": 2},
            {"status": 404, "error": "unknown_block", "count": 1},
        ],
    }
    runtime.broadcaster.unsubscribe(subscription)


async def test_ingest_counters_only_cover_the_last_hour(
    admin: httpx.AsyncClient, ingest_client: httpx.AsyncClient, clock: MutableClock
) -> None:
    started_ms = clock.now_ms()
    await push_block(ingest_client, clock, "core")
    await ingest_client.post("/ingest/blocks/core", content=b"{}")
    clock.advance(s=59 * 60)
    await push_block(ingest_client, clock, "market")
    ingest = (await admin.get(HEALTH)).json()["ingest"]
    assert ingest["since_ms"] == started_ms
    assert [row["block"] for row in ingest["accepted"]] == ["core", "market"]
    assert len(ingest["rejected"]) == 1
    clock.advance(s=60)
    ingest = (await admin.get(HEALTH)).json()["ingest"]
    assert ingest["since_ms"] > started_ms
    assert ingest["accepted"] == [{"block": "market", "count": 1}]
    assert ingest["rejected"] == []


async def test_user_requests_are_summed_up_per_route(
    admin: httpx.AsyncClient, client: httpx.AsyncClient, clock: MutableClock
) -> None:
    """只数用户端：后台自己的请求与写入口都不在里面。"""
    started_ms = clock.now_ms()
    await client.get("/api/me")
    await client.get("/api/me")
    clock.advance(s=60)
    await client.get("/api/blocks/core")
    assert (await admin.get(HEALTH)).json()["requests"] == {
        "window_min": 60,
        "since_ms": started_ms,
        "rows": [
            {"route": "/api/blocks/{name}", "status": "4xx", "count": 1},
            {"route": "/api/me", "status": "4xx", "count": 2},
        ],
    }


async def test_broadcaster_is_only_touched_on_the_event_loop_thread(
    admin: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[threading.Thread] = []

    def spy(_self: Broadcaster) -> int:
        seen.append(threading.current_thread())
        return 0

    monkeypatch.setattr(Broadcaster, "subscriber_count", property(spy))
    assert (await admin.get(HEALTH)).status_code == 200
    assert seen == [threading.current_thread()]


async def test_blocks_loaded_from_disk_are_parsed_too(
    clock: MutableClock, admin_token: str, runtime: Runtime
) -> None:
    envelope = parse_envelope("market", fixture_bytes("market"))
    runtime.blocks.put(StoredBlock.from_envelope(envelope, clock.now_ms()))
    reopened = build_runtime(runtime.settings, clock)
    handle = build(reopened, reopened.settings)
    try:
        transport = httpx.ASGITransport(app=handle.app, client=("127.0.0.1", 1))
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8082") as c:
            await c.post("/admin/api/login", json={"token": admin_token})
            rows = _by_name((await c.get(HEALTH)).json())
        assert rows["market"]["present"] is True
        assert rows["market"]["cadence_s"] == 60
    finally:
        handle.close()
        reopened.close()


# ---------------------------------------------------------------- 归档体量

_SCHEMA = """
CREATE TABLE block_history (
    block TEXT NOT NULL, generated_ms INTEGER NOT NULL, content_hash TEXT NOT NULL,
    schema_version TEXT NOT NULL, received_ms INTEGER NOT NULL, last_seen_ms INTEGER NOT NULL,
    body BLOB NOT NULL, PRIMARY KEY (block, generated_ms)
)
"""


def _make_archive(path: Path, rows: tuple[tuple[str, int], ...]) -> None:
    connection = sqlite3.connect(path)
    with connection:
        connection.execute(_SCHEMA)
        connection.executemany(
            "INSERT INTO block_history VALUES (?, ?, 'h', 'v', 0, 0, x'00')", rows
        )
    connection.close()


def test_stats_match_what_the_archive_module_writes(
    make_settings: SettingsFactory, tmp_path: Path
) -> None:
    """表由归档模块建：改了表名或列名，这里要先红。写入端还开着（WAL 未合并）与已关闭都要能读。"""
    settings = make_settings(archive_db_url=f"sqlite:///{tmp_path / 'archive.db'}")
    envelope = parse_envelope("market", fixture_bytes("market"))
    block = StoredBlock.from_envelope(envelope, 1)
    archive = ArchiveStore(settings.archive_db_url)
    later = replace(block, generated_ms=block.generated_ms + 60_000, content_hash="another")
    for item in (block, later):
        archive.record(item, schema_version=envelope.schema_version)
    while_open = read_archive_stats(settings, 1)
    archive.close()
    for stats in (while_open, read_archive_stats(settings, 1)):
        assert (stats.state, stats.rows) == ("ok", 2)
        assert stats.bytes is not None
        assert stats.bytes > 0
        assert stats.blocks[0].oldest_ms == block.generated_ms
        assert stats.blocks[0].newest_ms == later.generated_ms


async def test_archive_missing_is_not_an_error(admin: httpx.AsyncClient, tmp_path: Path) -> None:
    archive = (await admin.get(HEALTH)).json()["archive"]
    assert archive["state"] == "missing"
    assert [archive[k] for k in ("rows", "bytes")] == [None, None]
    assert not (tmp_path / "archive.db").exists()  # 只读打开，不能顺手建出空库


async def test_archive_stats_are_read_and_cached(
    admin: httpx.AsyncClient, tmp_path: Path, clock: MutableClock
) -> None:
    path = tmp_path / "archive.db"
    _make_archive(path, (("core", 100), ("core", 300), ("market", 200)))
    archive = (await admin.get(HEALTH)).json()["archive"]
    assert archive["state"] == "ok"
    assert archive["rows"] == 3
    assert archive["bytes"] >= path.stat().st_size
    assert archive["checked_ms"] == clock.now_ms()
    assert archive["blocks"] == [
        {"name": "core", "rows": 2, "oldest_ms": 100, "newest_ms": 300},
        {"name": "market", "rows": 1, "oldest_ms": 200, "newest_ms": 200},
    ]
    with sqlite3.connect(path) as connection:
        connection.execute(
            "INSERT INTO block_history VALUES ('market', 400, 'h', 'v', 0, 0, x'00')"
        )
    connection.close()
    assert (await admin.get(HEALTH)).json()["archive"]["rows"] == 3
    clock.advance(s=DEFAULT_LIMITS.archive_stats_ttl_s)
    assert (await admin.get(HEALTH)).json()["archive"]["rows"] == 4


def test_archive_states(make_settings: SettingsFactory, tmp_path: Path) -> None:
    url = f"sqlite:///{tmp_path / 'a b中文#%.db'}"
    disabled = make_settings(archive_enabled=False, archive_db_url=url)
    assert read_archive_stats(disabled, 1).state == "disabled"
    enabled = make_settings(archive_db_url=url)
    assert read_archive_stats(enabled, 1).state == "missing"
    path = tmp_path / "a b中文#%.db"
    sqlite3.connect(path).close()
    path.touch()
    assert read_archive_stats(enabled, 1).state == "missing"  # 库建了、表还没建
    _make_archive(path, (("core", 1),))
    assert read_archive_stats(enabled, 1).rows == 1
    other = make_settings(archive_db_url="postgresql://u:p@db/x")
    assert read_archive_stats(other, 1).state == "unsupported"


def test_corrupt_archive_is_reported_not_raised(
    make_settings: SettingsFactory, tmp_path: Path
) -> None:
    path = tmp_path / "bad.db"
    path.write_bytes(b"not a database" * 1000)
    settings = make_settings(archive_db_url=f"sqlite:///{path}")
    assert read_archive_stats(settings, 1).state == "error"
