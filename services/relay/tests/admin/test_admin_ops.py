"""数据健康里的运维告警：进行中的与最近的告警、渠道与心跳、上次备份、磁盘。"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from relay.config import Settings
from relay.db import DatabaseError
from relay.opsalert import view as view_module
from relay.opsalert.model import Alert
from relay.opsalert.store import OpsStore
from relay.runtime import Runtime
from relay.testing import MutableClock

HEALTH = "/admin/api/health"
HOOK = "https://hooks.invalid/bot/test-only-hook-0001"
BEAT = "https://beat.invalid/ping/test-only-beat"
MIN = 60_000


@pytest.fixture
def status_file(tmp_path: Path) -> Path:
    return tmp_path / "backup.status.json"


@pytest.fixture
def write_status(status_file: Path) -> Callable[[object], None]:
    def write(content: object) -> None:
        status_file.write_text(json.dumps(content))

    return write


@pytest.fixture
def settings(settings: Settings, status_file: Path) -> Settings:
    return settings.model_copy(
        update={
            "ops_feishu_webhook": SecretStr(HOOK),
            "ops_telegram_bot_token": SecretStr("000000:TEST-ONLY"),
            "ops_telegram_chat_id": "-1000000000001",
            "ops_heartbeat_url": SecretStr(BEAT),
            "ops_backup_status_path": status_file,
        }
    )


@pytest.fixture
def ops_store(runtime: Runtime) -> Iterator[OpsStore]:
    opened = OpsStore(runtime.db, runtime.settings.db_url)
    yield opened
    opened.close()


def _alert(opened_ms: int, resolved_ms: int | None = None, **changes: Any) -> Alert:
    fields: dict[str, Any] = {
        "key": "ops_block_stale:market",
        "rule_id": "ops_block_stale",
        "severity": "alert",
        "label": "行情服务",
        "lines": ("行情服务（market）：market，最久 5 分钟没有更新",),
        "notice": False,
        "opened_ms": opened_ms,
        "last_ms": opened_ms,
        "resolved_ms": resolved_ms,
        "notified_ms": opened_ms,
    }
    return Alert(**{**fields, **changes})


async def _ops(admin: httpx.AsyncClient) -> dict[str, Any]:
    response = await admin.get(HEALTH)
    assert response.status_code == 200
    ops: dict[str, Any] = response.json()["ops"]
    return ops


async def test_quiet_relay(admin: httpx.AsyncClient, runtime: Runtime, clock: MutableClock) -> None:
    now_ms = clock.now_ms()
    runtime.ops_status.update(running=True, started_ms=now_ms, round_ms=now_ms, open_alerts=())
    ops = await _ops(admin)
    disks = ops.pop("disks")
    assert ops == {
        "state": "running",
        "round_ms": now_ms,
        "channels": [
            {"name": "telegram", "failing": False},
            {"name": "feishu", "failing": False},
        ],
        "heartbeat": "pending",
        "open": [],
        "recent": [],
        "backup": {
            "state": "missing",
            "finished_ms": None,
            "ok": False,
            "failures": 0,
            "shrunk": [],
            "last_ok_ms": None,
        },
    }
    assert disks[0]["name"] == "数据目录"
    assert 0 < disks[0]["free_bytes"] < disks[0]["total_bytes"]


async def test_open_and_recent_alerts(
    admin: httpx.AsyncClient, runtime: Runtime, ops_store: OpsStore, clock: MutableClock
) -> None:
    now_ms = clock.now_ms()
    live = _alert(now_ms - 5 * MIN)
    closed = _alert(now_ms - 60 * MIN, now_ms - 30 * MIN)
    ops_store.save([closed])
    runtime.ops_status.update(
        running=True, round_ms=now_ms, open_alerts=(live,), failing=("feishu",), heartbeat_ok=False
    )
    ops = await _ops(admin)
    assert ops["open"] == [
        {
            "key": "ops_block_stale:market",
            "rule_id": "ops_block_stale",
            "severity": "alert",
            "title": "数据块停更：行情服务",
            "lines": ["行情服务（market）：market，最久 5 分钟没有更新"],
            "opened_ms": now_ms - 5 * MIN,
            "resolved_ms": None,
        }
    ]
    assert [row["resolved_ms"] for row in ops["recent"]] == [now_ms - 30 * MIN]
    assert [c["failing"] for c in ops["channels"]] == [False, True]
    assert ops["heartbeat"] == "failing"


async def test_history_of_a_removed_rule_is_still_readable(
    admin: httpx.AsyncClient, ops_store: OpsStore, clock: MutableClock
) -> None:
    """告警留 90 天，期间规则可能改名或删掉：旧的那行照样列出来，不能让整页打不开。"""
    at_ms = clock.now_ms() - 60 * MIN
    ops_store.save([_alert(at_ms, at_ms + MIN, key="ops_gone:x", rule_id="ops_gone")])
    (row,) = (await _ops(admin))["recent"]
    assert (row["rule_id"], row["title"]) == ("ops_gone", "ops_gone：行情服务")


async def test_recent_is_limited_to_fifty(
    admin: httpx.AsyncClient, ops_store: OpsStore, clock: MutableClock
) -> None:
    base = clock.now_ms() - 100 * MIN
    ops_store.save([_alert(base + n * MIN, base + n * MIN + 1) for n in range(60)])
    recent = (await _ops(admin))["recent"]
    assert len(recent) == 50
    assert recent[0]["opened_ms"] == base + 59 * MIN


async def test_saved_alerts_are_shown_before_the_first_round(
    admin: httpx.AsyncClient, runtime: Runtime, ops_store: OpsStore, clock: MutableClock
) -> None:
    """重启后的 3 分钟宽限期里还没有判断过，先显示上次停下时的账本。"""
    ops_store.save([_alert(clock.now_ms() - MIN)])
    runtime.ops_status.update(running=True, round_ms=clock.now_ms(), open_alerts=None)
    assert [row["title"] for row in (await _ops(admin))["open"]] == ["数据块停更：行情服务"]


@pytest.mark.parametrize(
    ("running", "judged", "later_s", "expected"),
    [
        (False, True, 0, "stopped"),
        (True, False, 0, "running"),
        (True, True, 60, "running"),
        (True, True, 600, "stalled"),
        (True, False, 600, "stalled"),  # 从启动起一轮都没成功过
    ],
)
async def test_states(
    admin: httpx.AsyncClient,
    runtime: Runtime,
    clock: MutableClock,
    running: bool,
    judged: bool,
    later_s: int,
    expected: str,
) -> None:
    now_ms = clock.now_ms()
    runtime.ops_status.update(
        running=running, started_ms=now_ms, round_ms=now_ms if judged else None
    )
    clock.advance(s=later_s)
    assert (await _ops(admin))["state"] == expected


async def test_backup_status_is_read_from_the_file(
    admin: httpx.AsyncClient, write_status: Callable[..., None], clock: MutableClock
) -> None:
    now_ms = clock.now_ms()
    written = {
        "finished_ms": now_ms,
        "ok": False,
        "failures": 1,
        "shrunk": ["market"],
        "last_ok_ms": now_ms - 1,
    }
    write_status(written)
    assert (await _ops(admin))["backup"] == {"state": "present", **written}


async def test_unreadable_parts_do_not_break_the_page(
    admin: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*_args: object) -> object:
        raise DatabaseError("database is locked")

    def no_disk(*_args: object) -> object:
        raise PermissionError("denied")

    monkeypatch.setattr(OpsStore, "recent", fail)
    monkeypatch.setattr(OpsStore, "open_alerts", fail)
    monkeypatch.setattr(view_module, "read_disks", no_disk)
    ops = await _ops(admin)
    assert (ops["open"], ops["recent"], ops["disks"]) == ([], None, None)


async def test_no_secret_in_the_response(admin: httpx.AsyncClient) -> None:
    text = (await admin.get(HEALTH)).text
    assert not [part for part in ("test-only", "TEST-ONLY", "-1000000000001") if part in text]


def test_switched_off(runtime: Runtime, ops_store: OpsStore, clock: MutableClock) -> None:
    """关掉之后没有人再判断：上次没恢复的那些不再当成进行中，历史照样能看。"""
    past = clock.now_ms() - 60 * MIN
    ops_store.save([_alert(past), _alert(past - 1, past)])
    off = runtime.settings.model_copy(update={"ops_enabled": False})
    ops = view_module.ops_view(ops_store, runtime.ops_status, off, clock.now_ms())
    assert (ops["state"], ops["open"]) == ("off", [])
    assert len(ops["recent"]) == 1
