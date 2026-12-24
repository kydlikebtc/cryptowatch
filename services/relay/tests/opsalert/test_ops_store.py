"""落库：告警来回不丢字段、重启接着算、投递记录、清理，以及库出错时的取舍。"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing
from dataclasses import replace
from pathlib import Path

import pytest

from relay.config import Settings
from relay.db import DatabaseError
from relay.opsalert.model import Alert
from relay.opsalert.store import OpsStore
from relay.runtime import Runtime
from sentinelkit import Delivery, DeliveryStore

from .ops_kit import DAY, HOUR, NOW

ALERT = Alert(
    key="ops_block_stale:market",
    rule_id="ops_block_stale",
    severity="alert",
    label="行情服务",
    lines=("第一行", "第二行"),
    notice=False,
    opened_ms=NOW,
    last_ms=NOW,
    members=("market", "ladder"),
    seen=(("market", NOW), ("ladder", NOW)),
    flapping=True,
    clearing_ms=NOW + 5,
    notified_ms=NOW,
    event_id="0123456789abcdef",
)


@pytest.fixture
def store(runtime: Runtime) -> Iterator[OpsStore]:
    opened = OpsStore(runtime.db, runtime.settings.db_url)
    yield opened
    opened.close()


def test_alerts_survive_a_round_trip(store: OpsStore) -> None:
    store.save([ALERT])
    assert store.load(NOW - DAY).open == {ALERT.key: ALERT}
    later = replace(ALERT, last_ms=NOW + 9, members=("market",))
    store.save([later])
    assert store.load(NOW - DAY).open == {ALERT.key: later}


def test_load_returns_the_latest_closed_one_per_key(store: OpsStore) -> None:
    first = replace(ALERT, resolved_ms=NOW + HOUR)
    second = replace(ALERT, opened_ms=NOW + 2 * HOUR, resolved_ms=NOW + 3 * HOUR)
    old = replace(ALERT, key="ops_disk_low:数据目录", resolved_ms=NOW - 2 * DAY)
    store.save([first, second, old])
    book = store.load(NOW - DAY)
    assert book.open == {}
    assert book.closed == {ALERT.key: second}


def test_open_and_recently_closed_are_listed_separately(store: OpsStore) -> None:
    closed = [
        replace(ALERT, key=f"ops_source_down:{i}", opened_ms=NOW + i, resolved_ms=NOW + 100 + i)
        for i in range(4)
    ]
    store.save([ALERT, *closed])
    assert store.open_alerts() == (ALERT,)
    assert [alert.opened_ms - NOW for alert in store.recent(3)] == [3, 2, 1]


def test_installed_mark_is_written_once(store: OpsStore) -> None:
    assert store.installed_ms(NOW) == NOW
    assert store.installed_ms(NOW + DAY) == NOW


def test_deliveries(store: OpsStore) -> None:
    assert isinstance(store, DeliveryStore)
    failed = Delivery("0123456789abcdef", "telegram", "failed", 4, NOW, "HTTP 503")
    store.record_delivery(failed)
    store.record_delivery(Delivery("0123456789abcdef", "feishu", "sent", 1, NOW))
    sent = replace(failed, status="sent", error=None)
    store.record_delivery(sent)
    rows = store.deliveries_for(["0123456789abcdef", "ffffffffffffffff"])
    assert [(row.channel, row.status) for row in rows] == [("feishu", "sent"), ("telegram", "sent")]
    assert store.deliveries_for([]) == ()


def test_prune_keeps_what_is_still_open(store: OpsStore) -> None:
    done = replace(ALERT, key="ops_backup", resolved_ms=NOW + 1)
    store.save([ALERT, done])
    store.record_delivery(Delivery("0123456789abcdef", "telegram", "sent", 1, NOW))
    store.prune(NOW + DAY)
    assert store.recent(10) == ()
    assert store.open_alerts() == (ALERT,)
    assert store.deliveries_for(["0123456789abcdef"]) == ()


def test_unreadable_row_does_not_hide_the_others(
    store: OpsStore, settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    store.save([ALERT, replace(ALERT, key="ops_backup")])
    path = settings.db_url.removeprefix("sqlite:///")
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("UPDATE ops_alerts SET detail_json='{' WHERE key='ops_backup'")
    assert set(store.load(NOW - DAY).open) == {ALERT.key}
    assert "ops_alert_row_unreadable" in caplog.text


def test_when_the_log_is_unreadable_sending_twice_beats_not_sending(
    store: OpsStore, settings: Settings
) -> None:
    """调度器查不了重就不发；运维告警宁可重复，也不能因为库出错而哑掉。"""
    path = settings.db_url.removeprefix("sqlite:///")
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("DROP TABLE ops_deliveries")
    assert store.deliveries_for(["0123456789abcdef"]) == ()
    with pytest.raises(DatabaseError):
        store.record_delivery(Delivery("0123456789abcdef", "telegram", "sent", 1, NOW))


def test_tables_do_not_touch_the_login_schema(store: OpsStore, settings: Settings) -> None:
    path = Path(settings.db_url.removeprefix("sqlite:///"))
    with closing(sqlite3.connect(path)) as conn:
        names = {
            row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
    assert {"ops_alerts", "ops_deliveries", "ops_marks", "subscription_codes"} <= names
