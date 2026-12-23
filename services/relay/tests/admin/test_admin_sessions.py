"""在线会话、踢出、登录审计与「疑似共享」提示。"""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from relay.admin.limits import DEFAULT_LIMITS
from relay.models import LoginResult
from relay.runtime import Runtime
from relay.testing import START_MS, ClientFactory, MutableClock, issue_code, login

SESSIONS = "/admin/api/sessions"
LOGINS = "/admin/api/audit/logins"
HOUR_MS = 3_600_000


async def test_lists_sessions_with_label_and_online_flag(
    admin: httpx.AsyncClient, runtime: Runtime, new_client: ClientFactory, clock: MutableClock
) -> None:
    first, second = issue_code(runtime, label="甲"), issue_code(runtime, label="乙")
    await login(new_client(ip="198.51.100.1", user_agent="ua-a"), first.plaintext)
    clock.advance(s=DEFAULT_LIMITS.online_window_s + 1)
    await login(new_client(ip="198.51.100.2", user_agent="ua-b"), second.plaintext)

    body = (await admin.get(SESSIONS)).json()
    assert body["now_ms"] == clock.now_ms()
    assert [(s["label"], s["ip"], s["online"]) for s in body["sessions"]] == [
        ("甲", "198.51.100.1", False),
        ("乙", "198.51.100.2", True),
    ]
    assert set(body["sessions"][0]) == {
        "id", "code_id", "label", "created_ms", "last_seen_ms", "user_agent", "ip", "online",
    }  # fmt: skip

    only = (await admin.get(SESSIONS, params={"code_id": second.record.id})).json()["sessions"]
    assert [s["label"] for s in only] == ["乙"]


async def test_token_and_code_hashes_are_never_exposed(
    admin: httpx.AsyncClient, runtime: Runtime, client: httpx.AsyncClient
) -> None:
    issued = issue_code(runtime)
    await login(client, issued.plaintext)
    with runtime.db.read() as repo:
        (session,), (code,) = repo.list_sessions(), repo.list_codes()
    for path in (SESSIONS, "/admin/api/codes", LOGINS, "/admin/api/audit/admin"):
        text = (await admin.get(path)).text
        assert session.token_hash not in text
        assert code.code_hash not in text


@pytest.mark.parametrize("value", ["abc", "-1", "0", "1.5", str(2**63)])
async def test_bad_code_id_filter(admin: httpx.AsyncClient, value: str) -> None:
    response = await admin.get(SESSIONS, params={"code_id": value})
    assert (response.status_code, response.json()) == (400, {"error": "invalid_code_id"})


async def test_kick(admin: httpx.AsyncClient, runtime: Runtime, client: httpx.AsyncClient) -> None:
    await login(client, issue_code(runtime).plaintext)
    (session,) = (await admin.get(SESSIONS)).json()["sessions"]
    response = await admin.post(f"{SESSIONS}/{session['id']}/kick", json={})
    assert (response.status_code, response.json()) == (200, {"ok": True})
    assert (await client.get("/api/me")).status_code == 401
    again = await admin.post(f"{SESSIONS}/{session['id']}/kick", json={})
    assert (again.status_code, again.json()) == (404, {"error": "session_not_found"})
    huge = await admin.post(f"{SESSIONS}/{2**63}/kick", json={})
    assert huge.status_code == 404
    entries = (await admin.get("/admin/api/audit/admin")).json()["entries"]
    kicks = [(e["target"], e["detail"]["outcome"]) for e in entries if e["action"] != "login"]
    target = f"session:{session['id']}"
    assert kicks == [(target, "not_found"), (target, "ok")]


def _seed_login(
    runtime: Runtime, code_id: int | None, ip: str, at_ms: int, result: LoginResult
) -> None:
    with runtime.db.write() as repo:
        repo.add_audit(code_id=code_id, ip=ip, user_agent="ua", result=result, now_ms=at_ms)


async def test_login_audit_window_and_order(admin: httpx.AsyncClient, runtime: Runtime) -> None:
    issued = issue_code(runtime, label="甲")
    ok, bad = LoginResult.SUCCESS, LoginResult.INVALID_CODE
    _seed_login(runtime, issued.record.id, "198.51.100.1", START_MS - 30 * HOUR_MS, ok)
    _seed_login(runtime, issued.record.id, "198.51.100.1", START_MS - 2 * HOUR_MS, ok)
    _seed_login(runtime, None, "198.51.100.9", START_MS - HOUR_MS, bad)

    body = (await admin.get(LOGINS)).json()
    assert (body["hours"], body["total"], body["truncated"]) == (24, 2, False)
    assert [(e["label"], e["result"], e["ip"]) for e in body["entries"]] == [
        (None, "invalid_code", "198.51.100.9"),
        ("甲", "success", "198.51.100.1"),
    ]
    wider = (await admin.get(LOGINS, params={"hours": 48})).json()
    assert (wider["hours"], wider["total"]) == (48, 3)


async def test_login_audit_is_bounded(
    admin: httpx.AsyncClient, runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    extra = 3
    with runtime.db.write() as repo:
        for index in range(DEFAULT_LIMITS.audit_rows + extra):
            repo.add_audit(
                code_id=None,
                ip="198.51.100.9",
                user_agent=str(index),
                result=LoginResult.INVALID_CODE,
                now_ms=START_MS - 1,
            )
    body = (await admin.get(LOGINS)).json()
    assert (body["total"], body["truncated"]) == (DEFAULT_LIMITS.audit_rows + extra, True)
    assert len(body["entries"]) == DEFAULT_LIMITS.audit_rows
    assert body["entries"][0]["user_agent"] == str(DEFAULT_LIMITS.audit_rows + extra - 1)


@pytest.mark.parametrize("hours", ["0", "-1", "abc", "721", "9" * 30])
async def test_bad_hours(admin: httpx.AsyncClient, hours: str) -> None:
    response = await admin.get(LOGINS, params={"hours": hours})
    assert (response.status_code, response.json()) == (400, {"error": "invalid_hours"})


async def test_sharing_hint_counts_distinct_ips_in_24h(
    admin: httpx.AsyncClient, runtime: Runtime
) -> None:
    shared = issue_code(runtime, label="共享", devices=2).record.id
    roaming = issue_code(runtime, label="换网", devices=2).record.id
    steady = issue_code(runtime, label="稳定", devices=2).record.id
    ok = LoginResult.SUCCESS
    recent, old = START_MS - HOUR_MS, START_MS - 25 * HOUR_MS
    for ip in ("198.51.100.1", "198.51.100.2", "198.51.100.3", "198.51.100.3"):
        _seed_login(runtime, shared, ip, recent, ok)
    # IPv6 同一个 /64 只算一个来源
    for ip in ("2001:db8::1", "2001:db8::2", "198.51.100.7"):
        _seed_login(runtime, roaming, ip, recent, ok)
    _seed_login(runtime, roaming, "198.51.100.8", old, ok)  # 24 小时之外不算
    _seed_login(runtime, roaming, "198.51.100.9", recent, LoginResult.EXPIRED)  # 没登进去不算
    _seed_login(runtime, steady, "198.51.100.5", recent, ok)

    body: dict[str, Any] = (await admin.get(LOGINS, params={"hours": 1})).json()["sharing"]
    assert body["window_h"] == 24
    assert body["codes"] == [
        {
            "code_id": shared,
            "label": "共享",
            "max_devices": 2,
            "distinct_ips": 3,
            "suspected": True,
        },
        {
            "code_id": roaming,
            "label": "换网",
            "max_devices": 2,
            "distinct_ips": 2,
            "suspected": False,
        },
    ]
