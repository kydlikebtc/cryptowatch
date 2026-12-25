"""一轮接一轮地跑：真的块存储与库，只有时钟是假的。验收 7.4 就是第一条。"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field

import pytest

from contract import BLOCK_SPECS, DataHealth, SentinelEvent
from relay.db import DatabaseError
from relay.opsalert.monitor import OpsMonitor
from relay.opsalert.publishers import PUBLISHERS
from relay.opsalert.store import OpsStore
from relay.runtime import Runtime
from relay.testing import MutableClock
from sentinelkit import Delivery

from .conftest import GRACE_S, MonitorFactory
from .ops_kit import HOUR, MIN, logged
from .test_ops_facts import put_block

ROUND_S = 30
SERVICES = {publisher.key: publisher.blocks for publisher in PUBLISHERS}


def _healthy(name: str, now_ms: int) -> tuple[DataHealth, ...]:
    """契约样例里有几个数据源本来就是断的：换成都正常的。"""
    if name not in {"core", "market", "hl_positions"}:
        return ()
    return (DataHealth(source=f"{name}.ws", ok=True, last_ok_ms=now_ms, latency_ms=1, error=None),)


@dataclass
class _Site:
    """模拟整站：活着的服务按各自周期发块，中继每 30 秒判断一次。"""

    runtime: Runtime
    clock: MutableClock
    monitor: OpsMonitor
    alive: set[str] = field(default_factory=lambda: set(SERVICES))
    sent: list[SentinelEvent] = field(default_factory=list)
    _due: dict[str, int] = field(default_factory=dict)

    def _publish(self) -> None:
        now_ms = self.clock.now_ms()
        for service in self.alive:
            for name in SERVICES[service]:
                if now_ms >= self._due.get(name, 0):
                    put_block(self.runtime, name, now_ms, *_healthy(name, now_ms))
                    self._due[name] = now_ms + BLOCK_SPECS[name].default_cadence_s * 1000

    def run(self, minutes: float) -> list[str]:
        """跑这么久，返回这段时间发出的标题。"""
        before = len(self.sent)
        for _ in range(int(minutes * 60 / ROUND_S)):
            self._publish()
            self.sent.extend(self.monitor.tick())
            self.clock.advance(s=ROUND_S)
        return [event.title for event in self.sent[before:]]


@pytest.fixture
def site(runtime: Runtime, clock: MutableClock, new_monitor: MonitorFactory) -> _Site:
    return _Site(runtime, clock, new_monitor())


def test_stopping_a_service_sends_one_alert_and_one_recovery(site: _Site) -> None:
    assert site.run(10) == []
    site.alive.discard("market")
    assert site.run(2) == []  # 最后一次更新在停掉之前不到一分钟
    assert site.run(2) == ["数据块停更：行情服务"]
    assert site.run(56) == []  # 期权（5 分钟）、关键位（15 分钟）陆续过期，也不再发
    assert site.sent[-1].severity == "alert"
    site.alive.add("market")
    assert site.run(10) == ["数据块恢复更新：行情服务"]
    assert site.run(30) == []


def test_two_services_stopping_together_are_one_message(site: _Site) -> None:
    site.run(5)
    site.alive -= {"market", "chain"}
    assert site.run(10) == ["数据块停更：链上服务、行情服务"]


def test_blocks_never_received_are_never_reported(site: _Site) -> None:
    site.alive = {"market"}
    assert site.run(60) == []


def test_restart_during_an_outage_neither_repeats_nor_recovers(
    site: _Site, new_monitor: MonitorFactory, ops_store: OpsStore
) -> None:
    site.run(5)
    site.alive.discard("market")
    (opened,) = [event for _ in [site.run(10)] for event in site.sent]
    ops_store.record_delivery(Delivery(opened.id, "telegram", "sent", 1, opened.ts_ms))
    site.monitor = new_monitor()
    assert site.run(60) == []
    site.alive.add("market")
    assert site.run(5) == ["数据块恢复更新：行情服务"]


def test_restart_after_a_long_stop_is_quiet(
    site: _Site, new_monitor: MonitorFactory, clock: MutableClock
) -> None:
    """中继自己停了 3 小时：盘上的块都是旧的，但各服务还活着，不该报任何停更。"""
    site.run(5)
    clock.advance(s=3 * 3600)
    site.monitor = new_monitor()
    # 重启后各服务下一次到点才发：慢的要等满一个周期。
    for name, spec in BLOCK_SPECS.items():
        site._due[name] = clock.now_ms() + spec.default_cadence_s * 1000 - 1
    assert site.run(90) == []


def _sleep(site: _Site, hours: float) -> None:
    """整台机器睡眠：时间照走，谁也没干活；唤醒后各服务下一次到点才发。"""
    site.clock.advance(s=hours * 3600)
    for name, spec in BLOCK_SPECS.items():
        site._due[name] = site.clock.now_ms() + spec.default_cadence_s * 1000 - 1


def test_waking_from_sleep_is_quiet(site: _Site, caplog: pytest.LogCaptureFixture) -> None:
    """电脑睡了 3 小时：盘上的块都过期了，但各服务也刚醒，不该先报停更再报恢复。"""
    site.run(10)
    _sleep(site, 3)
    assert site.run(90) == []
    paused = f"ops_rounds_paused {{'gap_s': {3 * 3600 + ROUND_S}.0, 'decision': 'grace_again'}}"
    assert logged(caplog).count("ops_rounds_paused") == 1
    assert paused in logged(caplog)


def test_short_naps_with_the_lid_closed_are_quiet(site: _Site) -> None:
    """合着盖子时系统每隔一两分钟醒几秒：中继判断得了一轮，各服务却来不及把块推上来。"""
    site.run(10)
    for nap_s in (103, 62, 75):
        site.clock.advance(s=nap_s)
        site.sent.extend(site.monitor.tick())
    assert site.run(10) == []
    assert site.sent == []


def test_service_that_never_wakes_is_still_reported(site: _Site) -> None:
    site.run(10)
    _sleep(site, 3)
    site.alive.discard("market")
    assert site.run(10) == ["数据块停更：行情服务"]


def test_sleep_during_an_outage_neither_repeats_nor_recovers(site: _Site) -> None:
    site.run(5)
    site.alive.discard("market")
    assert site.run(10) == ["数据块停更：行情服务"]
    _sleep(site, 3)
    assert site.run(30) == []
    site.alive.add("market")
    assert site.run(40) == ["数据块恢复更新：行情服务"]  # 每小时一次的块也更新了才算恢复


def test_nothing_is_judged_during_the_grace_period(
    site: _Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(**_kwargs: object) -> object:
        raise AssertionError("宽限期内不该取数")

    monkeypatch.setattr(site.monitor._reader, "read", fail)
    assert site.run(GRACE_S / 60 - 0.5) == []
    monkeypatch.undo()


def test_message_lost_in_a_restart_is_sent_again(
    site: _Site, new_monitor: MonitorFactory, ops_store: OpsStore
) -> None:
    site.run(5)
    site.alive.discard("chain")
    assert site.run(5) == ["数据块停更：链上服务"]
    site.monitor = new_monitor()  # 没有投递记录：消息还在队列里进程就停了
    assert site.run(10) == ["数据块停更：链上服务"]
    (alert,) = ops_store.open_alerts()
    assert alert.event_id == site.sent[-1].id
    site.monitor = new_monitor(has_channels=False)  # 没有渠道就没有投递记录，不能每次重启都报
    assert site.run(10) == []


def test_reminder_after_six_hours(site: _Site, clock: MutableClock) -> None:
    site.run(5)
    site.alive.discard("chain")
    site.run(5)
    clock.advance(ms=6 * HOUR - 10 * MIN)
    for name in SERVICES["market"] + SERVICES["squeeze"]:
        site._due[name] = 0
    titles = site.run(20)
    assert titles == ["仍未恢复：数据块停更：链上服务"]


# ---------------------------------------------------------------- 日志与出错


def test_without_channels_everything_is_in_the_log(
    site: _Site, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("INFO")
    site.run(5)
    site.alive.discard("market")
    site.run(10)
    site.alive.add("market")
    site.run(5)
    text = logged(caplog)
    assert "ops_alert_opened" in text
    assert "ops_alert_resolved" in text
    assert "行情服务" in text


def test_alerts_go_out_even_when_they_cannot_be_saved(
    site: _Site, ops_store: OpsStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """盘满时库写不进，而那正是最需要告警的时候；写不进的留着，库好了再补。"""
    site.run(5)

    def full(_alerts: Iterable[object]) -> None:
        raise DatabaseError("database or disk is full")

    monkeypatch.setattr(ops_store, "save", full)
    site.alive.discard("market")
    assert site.run(10) == ["数据块停更：行情服务"]
    assert ops_store.open_alerts() == ()
    monkeypatch.undo()
    site.run(1)
    assert [alert.key for alert in ops_store.open_alerts()] == ["ops_block_stale:market"]


def test_unreadable_store_is_retried_next_round(
    site: _Site, ops_store: OpsStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    site.run(GRACE_S / 60)  # 一轮一轮走完宽限期：一次跳过去会被当成睡眠

    def locked(_since_ms: int) -> object:
        raise DatabaseError("database is locked")

    monkeypatch.setattr(ops_store, "load", locked)
    with pytest.raises(DatabaseError):
        site.monitor.tick()
    monkeypatch.undo()
    assert site.monitor.tick() == ()


def test_quiet_rounds_do_not_write(
    site: _Site, ops_store: OpsStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """写入要占用登录也在用的那把锁：没有变化就不写。"""
    site.run(5)
    site.alive.discard("market")
    site.run(5)
    writes: list[object] = []
    monkeypatch.setattr(ops_store, "save", writes.append)
    site.run(5)
    assert writes == []


def test_open_alerts_are_live_in_memory(site: _Site, ops_store: OpsStore) -> None:
    """「多久没更新」每轮都在变，库里只有上次有变化时的，页面要用内存里这一份。"""
    site.run(5)
    site.alive.discard("market")
    site.run(20)
    (live,), (stored,) = site.monitor.open_alerts or (), ops_store.open_alerts()
    assert (live.key, live.opened_ms) == (stored.key, stored.opened_ms)
    assert live.last_ms > stored.last_ms
    assert live.lines != stored.lines
