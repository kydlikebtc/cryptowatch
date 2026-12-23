"""订阅码管理：明文只出现一次、吊销踢人、延期、参数校验、审计写不进去就不执行。"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from relay.admin import AdminHandle
from relay.admin.audit import AdminAudit
from relay.admin.limits import DEFAULT_LIMITS
from relay.db import DatabaseError
from relay.models import CodeStatus
from relay.runtime import Runtime
from relay.testing import DAY_MS, ClientFactory, MutableClock, issue_code, login

CODES = "/admin/api/codes"


def _new(**overrides: Any) -> dict[str, Any]:
    return {"label": "张三", "days": 30, "devices": 2, "count": 1, "note": None, **overrides}


async def _audit(admin: httpx.AsyncClient) -> list[dict[str, Any]]:
    entries = (await admin.get("/admin/api/audit/admin")).json()["entries"]
    return [e for e in entries if e["action"] != "login"]


async def test_created_code_works_and_is_listed_without_plaintext(
    admin: httpx.AsyncClient, client: httpx.AsyncClient, clock: MutableClock
) -> None:
    response = await admin.post(CODES, json=_new(note="第一批"))
    assert response.status_code == 201
    assert response.headers["cache-control"] == "no-store"
    (created,) = response.json()["codes"]
    assert created["code"].startswith("TEST-")
    assert created["expires_ms"] == clock.now_ms() + 30 * DAY_MS

    assert (await login(client, created["code"])).status_code == 204  # 真的能登录公开应用

    listing = await admin.get(CODES)
    assert listing.json() == {
        "now_ms": clock.now_ms(),
        "codes": [
            {
                "id": created["id"],
                "label": "张三",
                "state": "active",
                "created_ms": clock.now_ms(),
                "expires_ms": clock.now_ms() + 30 * DAY_MS,
                "max_devices": 2,
                "active_devices": 1,
                "note": "第一批",
            }
        ],
    }


async def test_plaintext_appears_only_in_that_one_response(
    admin: httpx.AsyncClient,
    dump_db: Callable[[], str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    response = await admin.post(CODES, json=_new(count=3))
    plaintexts = [c["code"] for c in response.json()["codes"]]
    assert len(set(plaintexts)) == 3

    texts = [
        (await admin.get(path)).text
        for path in (CODES, "/admin/api/audit/admin", "/admin/api/health", "/admin/api/versions")
    ]
    texts += [dump_db(), "\n".join(f"{r.getMessage()} {r.__dict__}" for r in caplog.records)]
    for plaintext in plaintexts:
        for secret in (plaintext, plaintext.removeprefix("TEST-")):
            assert all(secret not in text for text in texts)


async def test_create_is_audited_with_ids_not_codes(admin: httpx.AsyncClient) -> None:
    created = (await admin.post(CODES, json=_new(count=2))).json()["codes"]
    (entry,) = await _audit(admin)
    assert entry["action"] == "codes.create"
    assert entry["target"] == "codes"
    assert entry["ip"] == "127.0.0.1"
    assert entry["detail"] == {
        "outcome": "ok",
        "label": "张三",
        "days": 30,
        "devices": 2,
        "count": 2,
        "code_ids": [c["id"] for c in created],
    }


@pytest.mark.parametrize(
    ("overrides", "error"),
    [
        ({"label": "   "}, "invalid_label"),
        ({"label": "x" * 201}, "invalid_label"),
        ({"days": 0}, "invalid_days"),
        ({"days": DEFAULT_LIMITS.max_days + 1}, "invalid_days"),
        ({"days": "30"}, "invalid_days"),
        ({"days": 1.5}, "invalid_days"),
        ({"devices": 0}, "invalid_devices"),
        ({"devices": DEFAULT_LIMITS.max_devices + 1}, "invalid_devices"),
        ({"count": 1001}, "invalid_count"),
        ({"count": True}, "invalid_count"),
        ({"note": "x" * 501}, "invalid_note"),
        ({"unexpected": 1}, "invalid_body"),
    ],
)
async def test_bad_create_parameters(
    admin: httpx.AsyncClient, runtime: Runtime, overrides: dict[str, Any], error: str
) -> None:
    response = await admin.post(CODES, json=_new(**overrides))
    assert (response.status_code, response.json()) == (422, {"error": error})
    with runtime.db.read() as repo:
        assert repo.list_codes() == ()
    assert await _audit(admin) == []


async def test_defaults_for_devices_count_and_note(
    admin: httpx.AsyncClient, runtime: Runtime
) -> None:
    response = await admin.post(CODES, json={"label": " 李四 ", "days": 7, "note": "  "})
    assert response.status_code == 201
    with runtime.db.read() as repo:
        (code,) = repo.list_codes()
    assert (code.label, code.max_devices, code.note) == ("李四", 1, None)


async def test_revoke_kicks_sessions(
    admin: httpx.AsyncClient, runtime: Runtime, new_client: ClientFactory
) -> None:
    issued = issue_code(runtime, devices=3)
    devices = [new_client() for _ in range(2)]
    for device in devices:
        await login(device, issued.plaintext)
    response = await admin.post(f"{CODES}/{issued.record.id}/revoke", json={})
    assert response.json() == {"ok": True, "sessions_kicked": 2}
    assert [(await d.get("/api/me")).status_code for d in devices] == [401, 401]
    assert (await admin.get(CODES)).json()["codes"][0]["state"] == CodeStatus.REVOKED.value
    (entry,) = await _audit(admin)
    assert (entry["action"], entry["target"]) == ("codes.revoke", f"code:{issued.record.id}")
    assert entry["detail"] == {"outcome": "ok", "sessions_kicked": 2}


async def test_extend_adds_days(
    admin: httpx.AsyncClient, runtime: Runtime, clock: MutableClock
) -> None:
    issued = issue_code(runtime, days=10)
    response = await admin.post(f"{CODES}/{issued.record.id}/extend", json={"days": 5})
    assert response.status_code == 200
    assert response.json() == {"ok": True, "expires_ms": clock.now_ms() + 15 * DAY_MS}
    (entry,) = await _audit(admin)
    assert entry["action"] == "codes.extend"
    assert entry["detail"] == {
        "outcome": "ok",
        "days": 5,
        "expires_ms": clock.now_ms() + 15 * DAY_MS,
    }


@pytest.mark.parametrize("days", [0, -1, DEFAULT_LIMITS.max_days + 1, "5", None])
async def test_bad_extend_days(admin: httpx.AsyncClient, runtime: Runtime, days: object) -> None:
    issued = issue_code(runtime)
    response = await admin.post(f"{CODES}/{issued.record.id}/extend", json={"days": days})
    assert (response.status_code, response.json()) == (422, {"error": "invalid_days"})


@pytest.mark.parametrize("code_id", ["999", str(2**63), str(10**40)])
async def test_unknown_code(admin: httpx.AsyncClient, code_id: str) -> None:
    revoke = await admin.post(f"{CODES}/{code_id}/revoke", json={})
    extend = await admin.post(f"{CODES}/{code_id}/extend", json={"days": 1})
    for response in (revoke, extend):
        assert (response.status_code, response.json()) == (404, {"error": "code_not_found"})


async def test_unknown_target_is_still_audited(admin: httpx.AsyncClient) -> None:
    await admin.post(f"{CODES}/999/revoke", json={})
    (entry,) = await _audit(admin)
    assert (entry["target"], entry["detail"]["outcome"]) == ("code:999", "not_found")


async def test_nothing_happens_when_the_audit_cannot_be_written(
    admin: httpx.AsyncClient,
    runtime: Runtime,
    handle: AdminHandle,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """每个改动都必须有审计行：先记「开始」，记不上就拒绝执行。"""
    issued = issue_code(runtime)

    def broken(*_args: object, **_kwargs: object) -> int:
        raise DatabaseError("数据库写入失败")

    monkeypatch.setattr("relay.admin.store.AdminStore.begin_action", broken)
    response = await admin.post(f"{CODES}/{issued.record.id}/revoke", json={})
    assert (response.status_code, response.json()) == (503, {"error": "audit_unavailable"})
    assert (await admin.post(CODES, json=_new())).status_code == 503
    with runtime.db.read() as repo:
        assert [c.status for c in repo.list_codes()] == [CodeStatus.ACTIVE]


async def test_failed_operation_is_marked_failed(
    admin: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_args: object, **_kwargs: object) -> int:
        raise DatabaseError("数据库写入失败")

    monkeypatch.setattr("relay.admin_ops.revoke_code", broken)
    response = await admin.post(f"{CODES}/1/revoke", json={})
    assert (response.status_code, response.json()) == (503, {"error": "storage_unavailable"})
    (entry,) = await _audit(admin)
    assert entry["detail"] == {"outcome": "failed", "error": "DatabaseError"}


async def test_result_survives_when_only_the_final_audit_update_fails(
    admin: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """操作已经生效而「结果」补写失败：审计里留着「开始」，明文照常返回，不能丢。"""

    def broken(*_args: object, **_kwargs: object) -> None:
        raise DatabaseError("数据库写入失败")

    monkeypatch.setattr("relay.admin.store.AdminStore.finish_action", broken)
    response = await admin.post(CODES, json=_new())
    assert response.status_code == 201
    assert len(response.json()["codes"]) == 1
    (entry,) = await _audit(admin)
    assert entry["detail"]["outcome"] == AdminAudit.STARTED
    assert "admin_audit_finish_failed" in {r.getMessage() for r in caplog.records}
