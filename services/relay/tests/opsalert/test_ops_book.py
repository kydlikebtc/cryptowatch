"""账本（纯函数）：只在越线与恢复时各发一条，持续时每 6 小时提醒，反复时不刷屏。"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field

from contract import Severity
from relay.opsalert.book import Book, take_turn
from relay.opsalert.model import Alert, Finding, Kind, Member, Message, Verdict
from relay.opsalert.rules import load_ops_rules
from relay.opsalert.texts import build_event

from .ops_kit import HOUR, MIN, NOW, S

CFG = load_ops_rules()
MARKET = "ops_block_stale:market"
BINANCE = "ops_source_down:binance.rest"


def _finding(
    key: str = MARKET,
    *members: Member,
    severity: Severity = "alert",
    label: str = "行情服务",
    notice: bool = False,
) -> Finding:
    return Finding(key, key.split(":")[0], severity, label, ("一行说明",), members, notice)


def _firing(*findings: Finding) -> Verdict:
    return Verdict(findings=findings)


@dataclass
class _Desk:
    """按时间往前走的账本：每次给出这一刻的判断，记下发了什么。"""

    now_ms: int = NOW
    book: Book = field(default_factory=Book)
    sent: list[Message] = field(default_factory=list)

    def at(self, minute: float, verdict: Verdict) -> tuple[Message, ...]:
        turn = take_turn(self.book, verdict, CFG, NOW + int(minute * MIN))
        self.book = turn.book
        self.sent.extend(turn.messages)
        return turn.messages

    def every(self, minutes: Iterable[float], verdict: Verdict) -> list[Kind]:
        return [message.kind for minute in minutes for message in self.at(minute, verdict)]

    @property
    def kinds(self) -> list[Kind]:
        return [message.kind for message in self.sent]


def _half_minutes(start: float, stop: float) -> list[float]:
    return [start + 0.5 * i for i in range(int((stop - start) * 2))]


def _only(book: Book) -> Alert:
    (alert,) = book.open.values()
    return alert


# ---------------------------------------------------------------- 越线与恢复


def test_one_message_when_it_breaks_and_one_when_it_recovers() -> None:
    desk = _Desk()
    assert desk.every(_half_minutes(0, 60), _firing(_finding())) == [Kind.OPENED]
    assert desk.every(_half_minutes(60, 120), Verdict()) == [Kind.RESOLVED]
    assert desk.book.open == {}
    closed = desk.book.closed[MARKET]
    assert closed.opened_ms == NOW
    assert closed.resolved_ms == NOW + 60 * MIN  # 恢复的时刻，不是确认恢复的时刻


def test_recovery_is_announced_only_after_it_holds() -> None:
    desk = _Desk()
    desk.at(0, _firing(_finding()))
    assert desk.at(5, Verdict()) == ()
    assert desk.at(5.5, _firing(_finding())) == ()  # 又坏了：还是同一件事
    assert desk.at(6, Verdict()) == ()
    assert [m.kind for m in desk.at(7, Verdict())] == [Kind.RESOLVED]


def test_flapping_does_not_flood() -> None:
    """每 4 分钟来一份：过期 1 分钟、正常 3 分钟，持续 5 小时。"""
    desk = _Desk()
    for minute in _half_minutes(0, 300):
        desk.at(minute, _firing(_finding()) if minute % 4 < 1 else Verdict())
    # 第二次越线照样立刻通知，此后要稳定半小时才报恢复。
    assert desk.kinds == [Kind.OPENED, Kind.RESOLVED, Kind.OPENED]
    assert desk.every(_half_minutes(300, 340), Verdict()) == [Kind.RESOLVED]


def test_second_outage_long_after_the_first_is_a_fresh_start() -> None:
    desk = _Desk()
    for start in (0, 60):
        desk.at(start, _firing(_finding()))
        desk.at(start + 5, Verdict())
        desk.at(start + 6, Verdict())
    assert desk.kinds == [Kind.OPENED, Kind.RESOLVED] * 2


def test_reminder_every_six_hours_while_it_lasts() -> None:
    desk = _Desk()
    kinds = desk.every(_half_minutes(0, 13 * 60), _firing(_finding()))
    assert kinds == [Kind.OPENED, Kind.REMINDER, Kind.REMINDER]
    assert desk.at(13 * 60, Verdict()) == ()
    assert [m.kind for m in desk.at(13 * 60 + 1, Verdict())] == [Kind.RESOLVED]


def test_reminders_of_one_rule_are_merged() -> None:
    a, b = _finding(BINANCE, label="binance.rest"), _finding("ops_source_down:okx", label="okx")
    desk = _Desk()
    desk.at(0, _firing(a))
    desk.at(60, _firing(a, b))
    (reminder,) = desk.at(6 * 60, _firing(a, b))
    assert [alert.label for alert in reminder.alerts] == ["binance.rest", "okx"]
    assert desk.every(_half_minutes(6 * 60 + 1, 12 * 60), _firing(a, b)) == []


# ---------------------------------------------------------------- 合并与扩大


def test_same_round_same_rule_is_one_message() -> None:
    desk = _Desk()
    findings = (_finding(), _finding("ops_block_stale:chain", label="链上服务"))
    (opened,) = desk.at(0, _firing(*findings, _finding(BINANCE, label="binance.rest")))[:1]
    assert [m.rule_id for m in desk.sent] == ["ops_block_stale", "ops_source_down"]
    event = build_event(opened, NOW, "v1")
    assert event.title == "数据块停更：行情服务、链上服务"
    desk.at(10, Verdict())
    kinds = [(m.kind, len(m.alerts)) for m in desk.at(12, Verdict())]
    assert kinds == [(Kind.RESOLVED, 2), (Kind.RESOLVED, 1)]


def test_blocks_of_a_dead_service_join_silently_as_they_expire() -> None:
    """服务停了：60 秒的块先过期，5 分钟的、1 小时的陆续跟上，都是同一件事。"""
    died = NOW - 3 * MIN
    fast, slow, hourly = (Member(n, died - i * S) for i, n in enumerate(("market", "options", "m")))
    desk = _Desk()
    desk.at(0, _firing(_finding(MARKET, fast)))
    desk.at(12, _firing(_finding(MARKET, fast, slow)))
    desk.at(180, _firing(_finding(MARKET, fast, slow, hourly)))
    assert desk.kinds == [Kind.OPENED]
    assert _only(desk.book).members == ("market", "options", "m")


def test_block_that_kept_updating_and_then_died_is_news() -> None:
    options = Member("options", NOW - 20 * MIN)
    desk = _Desk()
    desk.at(0, _firing(_finding(MARKET, options)))
    market = Member("market", NOW + 60 * MIN)  # 事件开始之后还更新过
    (worse,) = desk.at(64, _firing(_finding(MARKET, options, market)))
    assert worse.kind is Kind.WORSE
    assert build_event(worse, NOW, "v1").title == "情况加重：数据块停更：行情服务"
    assert desk.at(65, _firing(_finding(MARKET, options, market))) == ()


def test_flapping_member_of_an_open_incident_is_news_only_once() -> None:
    options = Member("options", NOW - 20 * MIN)
    desk = _Desk()
    for minute in _half_minutes(0, 300):
        down = minute % 4 < 1
        market = Member("market", NOW + int(minute * MIN) - 3 * MIN)
        members = (options, market) if down and minute > 8 else (options,)
        desk.at(minute, _firing(_finding(MARKET, *members)))
    assert desk.kinds == [Kind.OPENED, Kind.WORSE]


def test_getting_worse_is_news_and_falling_back_is_not() -> None:
    desk, key = _Desk(), "ops_disk_low:数据目录"
    levels: tuple[Severity, ...] = ("warn", "alert", "warn", "alert")
    for minute, severity in enumerate(levels):
        desk.at(minute, _firing(_finding(key, severity=severity, label="数据目录")))
    assert desk.kinds == [Kind.OPENED, Kind.WORSE]
    assert _only(desk.book).severity == "alert"


# ---------------------------------------------------------------- 说不准、没启用


def test_held_keys_neither_open_nor_recover() -> None:
    desk = _Desk()
    held = Verdict(held=frozenset({MARKET}), held_rules=frozenset({"ops_source_down"}))
    assert desk.at(0, held) == ()
    assert desk.book.open == {}
    desk.at(1, _firing(_finding(), _finding(BINANCE, label="binance.rest")))
    assert desk.every(_half_minutes(2, 300), held) == []
    assert set(desk.book.open) == {MARKET, BINANCE}


def test_held_rounds_do_not_restart_the_recovery_clock() -> None:
    """共享每 5 分钟才查一次，其余轮次都是「说不准」。"""
    desk = _Desk()
    desk.at(0, _firing(_finding()))
    desk.at(1, Verdict())
    desk.at(1.5, Verdict(held=frozenset({MARKET})))
    assert [m.kind for m in desk.at(2, Verdict())] == [Kind.RESOLVED]


def test_rule_switched_off_closes_quietly() -> None:
    desk = _Desk()
    desk.at(0, _firing(_finding()))
    assert desk.at(1, Verdict(off_rules=frozenset({"ops_block_stale"}))) == ()
    assert desk.book.open == {}


def test_alert_of_a_rule_that_no_longer_exists_closes_quietly() -> None:
    """换过规则文件或回退过版本：库里留着旧规则的告警，不能让每一轮判断都在它身上出错。"""
    desk = _Desk()
    gone = Alert("ops_gone:x", "ops_gone", "warn", "旧的", ("一行说明",), False, NOW, NOW)
    desk.book = Book(open={gone.key: gone})
    assert [m.rule_id for m in desk.at(1, _firing(_finding()))] == ["ops_block_stale"]
    assert set(desk.book.open) == {MARKET}
    assert desk.book.closed[gone.key].resolved_ms == NOW + MIN


# ---------------------------------------------------------------- 只提示一次的


def test_notice_has_no_recovery_no_reminder_and_at_most_one_a_day() -> None:
    desk = _Desk()
    hint = _finding("ops_code_sharing:7", severity="info", label="#7 甲组", notice=True)
    assert desk.every(range(0, 20 * 60, 5), _firing(hint)) == [Kind.OPENED]
    assert desk.every(range(20 * 60, 21 * 60, 5), Verdict()) == []
    assert desk.every(range(21 * 60, 23 * 60, 5), _firing(hint)) == []  # 当天第二次
    assert desk.every(range(23 * 60, 23 * 60 + 30, 5), Verdict()) == []
    # 静默过的那次不能把「上次提示」的时刻抹掉，也不能往后推。
    assert desk.every([23 * 60 + 40], _firing(hint)) == []
    assert desk.every([23 * 60 + 50], Verdict()) == []
    assert desk.every([24 * 60 + 10], _firing(hint)) == [Kind.OPENED]


# ---------------------------------------------------------------- 文案


def test_messages_say_how_long_it_lasted() -> None:
    desk = _Desk()
    desk.at(0, _firing(_finding()))
    (reminder,) = desk.at(6 * 60, _firing(_finding()))
    event = build_event(reminder, NOW + 6 * HOUR, "v1")
    assert event.title == "仍未恢复：数据块停更：行情服务"
    assert event.severity == "alert"
    assert event.lines[-1] == "6 小时前开始告警"
    desk.at(6 * 60 + 20, Verdict())
    (resolved,) = desk.at(6 * 60 + 25, Verdict())
    event = build_event(resolved, NOW + 7 * HOUR, "v1")
    assert (event.title, event.severity) == ("数据块恢复更新：行情服务", "info")
    assert event.lines == ("行情服务：告警后 6 小时恢复",)


def test_foreign_text_cannot_break_the_event() -> None:
    """标签与报错都是别处来的字符串：带换行的事件会被契约拒绝，整条告警就丢了。"""
    odd = Finding(BINANCE, "ops_source_down", "warn", "bin\nance", ("a\r\nb",))
    (opened,) = _Desk().at(0, _firing(odd))
    event = build_event(opened, NOW, "v1")
    assert "\n" not in event.title + "".join(event.lines)
    many = tuple(_finding(f"ops_source_down:{i}", label=f"源{i}") for i in range(8))
    (merged,) = _Desk().at(0, _firing(*many))
    assert build_event(merged, NOW, "v1").title == "数据源中断：源0、源1、源2 等 8 项"
