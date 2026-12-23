"""规则版本：从块里抽取、首次与最近出现时刻、评分线上 / 影子版本、旁路观察者。"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx
import pytest

from relay.admin import AdminHandle, build
from relay.admin.facts import extract_facts
from relay.admin.limits import DEFAULT_LIMITS
from relay.admin.store import AdminStore
from relay.blocks import StoredBlock
from relay.db import DatabaseError
from relay.ingest import create_ingest_app
from relay.runtime import Runtime
from relay.testing import MutableClock, fixture_bytes, fixture_dir, push_block

VERSIONS = "/admin/api/versions"
WAIT_S = 5


def _block(name: str, raw: bytes, received_ms: int) -> StoredBlock:
    data = json.loads(raw)
    return StoredBlock(name, data["content_hash"], data["generated_ms"], raw, received_ms)


def _mutated(name: str, changes: dict[str, Any], *, generated_ms: int) -> bytes:
    """改掉样例里的几个字段；只喂给抽取与观察者，不走契约校验，所以哈希随便填。"""
    data = json.loads(fixture_bytes(name))
    for path, value in changes.items():
        *parents, leaf = path.split(".")
        node = data["payload"]
        for key in parents:
            node = node[key]
        node[leaf] = value
    data["generated_ms"] = generated_ms
    data["content_hash"] = f"{generated_ms:064x}"
    return json.dumps(data, ensure_ascii=False).encode()


def _nested_version_paths(value: object, prefix: str = "") -> Iterator[str]:
    """payload 里全部不在数组内的 `*_version` 字段（数组里的是逐行版本，不算块的当前版本）。"""
    if not isinstance(value, dict):
        return
    for key, child in value.items():
        path = f"{prefix}{key}"
        if key.endswith("_version") and isinstance(child, str):
            yield path
        yield from _nested_version_paths(child, f"{path}.")


@pytest.mark.parametrize(
    "path", sorted(fixture_dir().glob("*.envelope.json")) + sorted(fixture_dir().glob("p4/*.json")),
    ids=lambda p: f"{p.parent.name}/{p.name}",
)  # fmt: skip
def test_no_version_field_in_the_contract_is_missed(path: Path) -> None:
    """契约样例里每一个版本字段都要被抽到；新增了嵌套的版本字段而这里没跟上就会失败。"""
    raw = path.read_bytes()
    data = json.loads(raw)
    facts = extract_facts(_block(data["block"], raw, 0))
    found = dict(facts.versions)
    assert found.pop("schema_version") == data["schema_version"]
    scorers = {role: found.pop(role) for role in ("live", "shadow") if role in found}
    expected = {
        p for p in _nested_version_paths(data["payload"]) if not p.endswith("scorer_version")
    }
    assert set(found) == expected
    if data["block"] == "score":
        assert scorers == {
            "live": "scorer_v0_1@0f3a9c1d5e72",
            "shadow": "scorer_v1_0@7b21e4d09c6f",
        }
    else:
        assert scorers == {}


def test_broken_body_yields_empty_facts(caplog: pytest.LogCaptureFixture) -> None:
    facts = extract_facts(StoredBlock("core", "0" * 64, 1, b"{", 1))
    assert (facts.cadence_s, facts.versions, facts.sources) == (None, (), ())
    assert "admin_block_unreadable" in {r.getMessage() for r in caplog.records}


async def test_versions_are_recorded_through_the_ingest_app(
    admin: httpx.AsyncClient, runtime: Runtime, handle: AdminHandle, clock: MutableClock
) -> None:
    """按装配约定把观察者挂到写入口上，走完整的推送流程。"""
    app = create_ingest_app(replace(runtime, observers=(handle.observer,)))
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 40000))
    seen_ms = clock.now_ms()
    async with httpx.AsyncClient(transport=transport, base_url="http://ingest.test") as ingest:
        for name in ("score", "options"):
            assert (await push_block(ingest, clock, name)).status_code == 200
    for wait_idle in (app.state.block_notifier.wait_idle, handle.observer.wait_idle):
        assert await asyncio.to_thread(wait_idle, WAIT_S)
    clock.advance(s=30)

    body = (await admin.get(VERSIONS)).json()
    assert body["now_ms"] == clock.now_ms()
    blocks = {b["block"]: b for b in body["blocks"]}
    assert list(blocks) == ["options", "score"]
    seen = {"first_seen_ms": seen_ms, "last_seen_ms": seen_ms}
    assert blocks["options"]["versions"] == [
        {"key": "schema_version", "version": "options-1.0", **seen},
        {"key": "rule_version", "version": "market-rules-v1", **seen},
    ]
    assert body["scorer"] == {
        "factor_set_version": "factors-v1",
        "live": {
            "scorer_version": "scorer_v0_1",
            "config_hash": "0f3a9c1d5e72",
            "status": "experimental",
            "first_seen_ms": seen_ms,
        },
        "shadow": {
            "scorer_version": "scorer_v1_0",
            "config_hash": "7b21e4d09c6f",
            "status": body["scorer"]["shadow"]["status"],
            "first_seen_ms": seen_ms,
        },
    }
    assert body["history"] == []


async def test_replaced_versions_move_to_history(
    admin: httpx.AsyncClient, runtime: Runtime, handle: AdminHandle, clock: MutableClock
) -> None:
    start = clock.now_ms()
    step_ms = DEFAULT_LIMITS.version_touch_interval_s * 1000
    changes = (
        {"rule_version": "market-rules-v1"},
        {"rule_version": "market-rules-v1"},
        {"rule_version": "market-rules-v2"},
    )
    for index, change in enumerate(changes):
        at = start + index * step_ms
        block = _block("options", _mutated("options", change, generated_ms=at), at)
        runtime.blocks.put(block)
        handle.observer.on_accepted(block)
    assert handle.observer.wait_idle(WAIT_S)
    body = (await admin.get(VERSIONS)).json()
    (options,) = body["blocks"]
    current = {v["key"]: v for v in options["versions"]}
    assert current["rule_version"]["version"] == "market-rules-v2"
    assert current["rule_version"]["first_seen_ms"] == start + 2 * step_ms
    assert current["schema_version"]["first_seen_ms"] == start
    assert body["history"] == [
        {
            "block": "options",
            "key": "rule_version",
            "version": "market-rules-v1",
            "first_seen_ms": start,
            "last_seen_ms": start + step_ms,
        }
    ]
    assert body["scorer"] == {"factor_set_version": None, "live": None, "shadow": None}


async def test_unchanged_versions_are_not_rewritten_every_time(
    handle: AdminHandle, clock: MutableClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    writes: list[int] = []
    original = AdminStore.touch_versions

    def spy(self: AdminStore, block: str, versions: Any, seen_ms: int) -> None:
        writes.append(seen_ms)
        original(self, block, versions, seen_ms)

    monkeypatch.setattr(AdminStore, "touch_versions", spy)
    start, interval = clock.now_ms(), DEFAULT_LIMITS.version_touch_interval_s * 1000
    for at in (start, start + 1, start + interval - 1, start + interval):
        handle.observer.on_accepted(_block("core", _mutated("core", {}, generated_ms=at), at))
    assert handle.observer.wait_idle(WAIT_S)
    assert writes == [start, start + interval]


async def test_blocks_already_present_are_recorded_at_startup(
    runtime: Runtime, clock: MutableClock, admin_token: str
) -> None:
    """刚启用后台时块已经在盘上：不必等下一次推送也看得到首次出现时刻。"""
    block = _block("options", fixture_bytes("options"), clock.now_ms())
    runtime.blocks.put(block)
    handle = build(runtime, runtime.settings)
    try:
        transport = httpx.ASGITransport(app=handle.app, client=("127.0.0.1", 1))
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8082") as c:
            await c.post("/admin/api/login", json={"token": admin_token})
            (options,) = (await c.get(VERSIONS)).json()["blocks"]
        assert {v["first_seen_ms"] for v in options["versions"]} == {
            min(block.generated_ms, block.received_ms)
        }
    finally:
        handle.close()


async def test_first_seen_survives_a_restart(
    runtime: Runtime, clock: MutableClock, admin_token: str
) -> None:
    first_ms = clock.now_ms()
    for index in range(2):
        at = first_ms + index * 1000
        handle = build(runtime, runtime.settings)
        block = _block("core", _mutated("core", {}, generated_ms=at), at)
        handle.observer.on_accepted(block)
        handle.close()
        handle.close()  # 幂等
    reopened = build(runtime, runtime.settings)
    try:
        transport = httpx.ASGITransport(app=reopened.app, client=("127.0.0.1", 1))
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8082") as c:
            await c.post("/admin/api/login", json={"token": admin_token})
            history = (await c.get(VERSIONS)).json()["history"]
        assert [(h["first_seen_ms"], h["last_seen_ms"]) for h in history] == [
            (first_ms, first_ms + 1000)
        ]
    finally:
        reopened.close()


def test_observer_returns_at_once_and_never_raises(
    handle: AdminHandle, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    release, calls = threading.Event(), []

    def stuck(*_args: object, **_kwargs: object) -> None:
        calls.append(threading.current_thread())
        assert release.wait(WAIT_S)
        raise DatabaseError("数据库写入失败")

    monkeypatch.setattr("relay.admin.store.AdminStore.touch_versions", stuck)
    block = _block("core", fixture_bytes("core"), 1)
    handle.observer.on_accepted(block)  # 落库卡住，这里也要立刻返回
    release.set()
    assert handle.observer.wait_idle(WAIT_S)
    assert calls != []
    assert calls[0] is not threading.current_thread()
    assert "rule_version_record_failed" in {r.getMessage() for r in caplog.records}

    # 失败的那次不算写过：下一份块会重试
    monkeypatch.undo()
    handle.observer.on_accepted(block)
    assert handle.observer.wait_idle(WAIT_S)
