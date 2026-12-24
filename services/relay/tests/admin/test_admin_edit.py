"""修改订阅码（设备上限、标签、备注）与恢复误吊销：只改该改的、都留审计。"""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from relay.admin.limits import DEFAULT_LIMITS
from relay.models import CodeStatus, SubscriptionCode
from relay.runtime import Runtime
from relay.testing import DAY_MS, ClientFactory, MutableClock, issue_code, login

CODES = "/admin/api/codes"


def _code(runtime: Runtime, code_id: int) -> SubscriptionCode:
    with runtime.db.read() as repo:
        code = repo.get_code(code_id)
    assert code is not None
    return code


async def _audit(admin: httpx.AsyncClient) -> list[tuple[str, str, dict[str, Any]]]:
    entries = (await admin.get("/admin/api/audit/admin")).json()["entries"]
    return [(e["action"], e["target"], e["detail"]) for e in entries if e["action"] != "login"]


# ---------------------------------------------------------------- 修改


async def test_lowering_the_limit_keeps_devices_until_the_next_login(
    admin: httpx.AsyncClient, runtime: Runtime, new_client: ClientFactory, clock: MutableClock
) -> None:
    issued = issue_code(runtime, devices=3)
    devices = [new_client() for _ in range(3)]
    for device in devices:
        await login(device, issued.plaintext)
        clock.advance(s=60)
    response = await admin.post(f"{CODES}/{issued.record.id}/edit", json={"devices": 1})
    assert (response.status_code, response.json()) == (
        200,
        {"ok": True, "label": "测试用户", "note": None, "max_devices": 1, "active_devices": 3},
    )
    assert [(await d.get("/api/me")).status_code for d in devices] == [200, 200, 200]
    newcomer = new_client()
    await login(newcomer, issued.plaintext)
    assert [(await d.get("/api/me")).status_code for d in (*devices, newcomer)] == [
        401, 401, 401, 200,
    ]  # fmt: skip
    assert await _audit(admin) == [
        (
            "codes.edit",
            f"code:{issued.record.id}",
            {"outcome": "ok", "devices": 1, "devices_before": 3},
        )
    ]


async def test_only_given_fields_change(admin: httpx.AsyncClient, runtime: Runtime) -> None:
    issued = issue_code(runtime, label="张三", devices=2)
    url = f"{CODES}/{issued.record.id}/edit"
    assert (await admin.post(url, json={"note": " 朋友 "})).status_code == 200
    assert (await admin.post(url, json={"label": " 李四 ", "devices": None})).status_code == 200
    after = _code(runtime, issued.record.id)
    assert (after.label, after.note, after.max_devices) == ("李四", "朋友", 2)
    assert (after.expires_at, after.code_hash) == (
        issued.record.expires_at,
        issued.record.code_hash,
    )
    cleared = await admin.post(url, json={"note": ""})
    assert cleared.json()["note"] is None
    assert _code(runtime, issued.record.id).note is None
    details = [detail for _action, _target, detail in await _audit(admin)]
    assert details == [
        {"outcome": "ok", "note_changed": True},
        {"outcome": "ok", "label": "李四", "label_before": "张三"},
        {"outcome": "ok", "note_changed": True},
    ]


@pytest.mark.parametrize(
    ("body", "error"),
    [
        ({}, "invalid_body"),
        ({"devices": None}, "invalid_body"),
        ({"devices": 0}, "invalid_devices"),
        ({"devices": DEFAULT_LIMITS.max_devices + 1}, "invalid_devices"),
        ({"devices": "3"}, "invalid_devices"),
        ({"label": "  "}, "invalid_label"),
        ({"label": "x" * (DEFAULT_LIMITS.max_label_chars + 1)}, "invalid_label"),
        ({"note": "x" * (DEFAULT_LIMITS.max_note_chars + 1)}, "invalid_note"),
        ({"devices": 2, "days": 3}, "invalid_body"),
    ],
)
async def test_bad_edits(
    admin: httpx.AsyncClient, runtime: Runtime, body: dict[str, Any], error: str
) -> None:
    issued = issue_code(runtime)
    response = await admin.post(f"{CODES}/{issued.record.id}/edit", json=body)
    assert (response.status_code, response.json()) == (422, {"error": error})
    assert _code(runtime, issued.record.id) == issued.record
    assert await _audit(admin) == []


# ---------------------------------------------------------------- 恢复


async def test_restore_undoes_a_revocation_but_not_the_kick(
    admin: httpx.AsyncClient, runtime: Runtime, client: httpx.AsyncClient, clock: MutableClock
) -> None:
    issued = issue_code(runtime, days=10)
    await login(client, issued.plaintext)
    await admin.post(f"{CODES}/{issued.record.id}/revoke", json={})
    assert (await login(client, issued.plaintext)).json() == {"error": "revoked"}
    clock.advance(s=3600)
    response = await admin.post(f"{CODES}/{issued.record.id}/restore", json={})
    assert (response.status_code, response.json()) == (
        200,
        {"ok": True, "state": "active", "expires_ms": issued.record.expires_at},
    )
    assert _code(runtime, issued.record.id) == issued.record, "只改状态，到期日不动"
    assert (await client.get("/api/me")).status_code == 401, "踢掉的设备要重新登录"
    assert (await login(client, issued.plaintext)).status_code == 204
    assert (await _audit(admin))[0] == (
        "codes.restore",
        f"code:{issued.record.id}",
        {"outcome": "ok", "state": "active"},
    )


async def test_restoring_an_expired_code_says_so(
    admin: httpx.AsyncClient, runtime: Runtime, clock: MutableClock, admin_token: str
) -> None:
    """恢复之后仍然登录不了：接口要说清楚，免得管理员以为已经好了。"""
    issued = issue_code(runtime, days=1)
    await admin.post(f"{CODES}/{issued.record.id}/revoke", json={})
    clock.advance(s=2 * DAY_MS // 1000)
    await admin.post("/admin/api/login", json={"token": admin_token})  # 后台会话只有 12 小时
    body = (await admin.post(f"{CODES}/{issued.record.id}/restore", json={})).json()
    assert (body["state"], body["expires_ms"]) == ("expired", issued.record.expires_at)
    assert _code(runtime, issued.record.id).status is CodeStatus.ACTIVE


async def test_restoring_a_code_that_is_not_revoked_changes_nothing(
    admin: httpx.AsyncClient, runtime: Runtime, client: httpx.AsyncClient
) -> None:
    issued = issue_code(runtime)
    await login(client, issued.plaintext)
    response = await admin.post(f"{CODES}/{issued.record.id}/restore", json={})
    assert response.status_code == 200
    assert (await client.get("/api/me")).status_code == 200
    ((_action, _target, detail),) = await _audit(admin)
    assert detail == {"outcome": "unchanged", "state": "active"}


@pytest.mark.parametrize(("action", "body"), [("edit", {"devices": 2}), ("restore", {})])
@pytest.mark.parametrize("code_id", ["999", str(2**63)])
async def test_unknown_code(
    admin: httpx.AsyncClient, code_id: str, action: str, body: dict[str, Any]
) -> None:
    response = await admin.post(f"{CODES}/{code_id}/{action}", json=body)
    assert (response.status_code, response.json()) == (404, {"error": "code_not_found"})
