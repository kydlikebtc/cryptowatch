"""宏观规则文件与日历兜底表：默认值、语义校验、外部目录覆盖。"""

from __future__ import annotations

import json
from collections.abc import Callable
from importlib import resources
from pathlib import Path
from typing import Any, get_args

import pytest

from contract.macro import MacroEventKind
from market.p4.macro.ruleset import (
    FALLBACK_FILE,
    MACRO_RULES_FILE,
    MacroV2Rules,
    load_calendar_fallback,
    load_macro_rules,
    parse_calendar_fallback,
    parse_macro_rules,
)
from market.rules import RulesError

Mutate = Callable[[dict[str, Any]], None]


def _packaged(name: str) -> dict[str, Any]:
    raw = resources.files("market.p4.macro").joinpath("rules", name).read_text(encoding="utf-8")
    parsed: dict[str, Any] = json.loads(raw)
    return parsed


def test_defaults_match_the_spec(rules: MacroV2Rules) -> None:
    assert rules.rule_version
    assert (rules.onchain.fetch_days, rules.onchain.publish_delay_h) == (9, 3)
    assert (rules.onchain.stale_after_h, rules.onchain.unavailable_after_h) == (36, 72)
    assert rules.qqq.max_age_h == 2
    assert (rules.calendar.horizon_days, rules.calendar.max_events) == (45, 12)
    assert rules.calendar.fomc_statement_local == "14:00"
    assert "CC BY 4.0" in rules.onchain.attribution
    assert "Bitview" in rules.onchain.attribution
    assert "非纳斯达克官方行情" in rules.qqq.note
    # 数值是 QQQ 的价格（几百美元），标题不能写成指数本身（两万多点）。
    assert "QQQ" in rules.qqq.title
    assert "指数" not in rules.qqq.title
    assert {k.kind for k in rules.calendar.kinds} == set(get_args(MacroEventKind))
    assert {u.id: u.reason for u in rules.unconnected} == {
        "etf_flow": "未接入：没有可向订阅用户展示的免费来源",
        "kalshi_fed": "未接入：待数据授权",
    }


def _set(path: str, value: object) -> Mutate:
    def mutate(data: dict[str, Any]) -> None:
        *parents, last = path.split(".")
        node = data
        for key in parents:
            node = node[key]
        node[last] = value

    return mutate


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (_set("onchain.unavailable_after_h", 36), "unavailable_after_h"),
        (_set("onchain.fetch_days", 6), "fetch_days"),
        (_set("onchain.pctile_min_days", 91), "pctile_min_days"),
        (_set("qqq.note", "没有占位符"), "venue"),
        (_set("qqq.bars_1h", 100), "bars_1h"),
        (_set("calendar.attribution", "没有占位符"), "agencies"),
        (_set("calendar.tz", "Mars/Olympus"), "Mars/Olympus"),
        (_set("calendar.fomc_statement_local", "2 pm"), "fomc_statement_local"),
        (_set("calendar.max_events", 13), "max_events"),
        (_set("extra", 1), "extra"),
        (lambda d: d["calendar"]["kinds"].pop(), "kinds"),
        (lambda d: d["unconnected"].append(d["unconnected"][0]), "unconnected"),
    ],
)
def test_bad_rules_are_rejected(mutate: Mutate, message: str) -> None:
    data = _packaged(MACRO_RULES_FILE)
    mutate(data)
    with pytest.raises(RulesError, match=message):
        parse_macro_rules(json.dumps(data))


def test_not_json() -> None:
    with pytest.raises(RulesError):
        parse_macro_rules(b"{")
    with pytest.raises(RulesError):
        parse_calendar_fallback(b"[]")


def test_rules_dir_overrides_the_packaged_file(tmp_path: Path) -> None:
    data = _packaged(MACRO_RULES_FILE) | {"rule_version": "macro-custom"}
    (tmp_path / MACRO_RULES_FILE).write_text(json.dumps(data), encoding="utf-8")
    (tmp_path / FALLBACK_FILE).write_text(
        json.dumps(_packaged(FALLBACK_FILE) | {"events": []}), encoding="utf-8"
    )
    assert load_macro_rules(tmp_path).rule_version == "macro-custom"
    assert load_calendar_fallback(tmp_path) == ()


def test_missing_file_in_rules_dir_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(RulesError, match=MACRO_RULES_FILE):
        load_macro_rules(tmp_path)
    with pytest.raises(RulesError, match=FALLBACK_FILE):
        load_calendar_fallback(tmp_path)


def test_fallback_rows_say_when_they_were_verified() -> None:
    rows = load_calendar_fallback()
    assert rows
    for row in rows:
        assert row.source_url.startswith("https://")
        assert row.verified_at is not None  # 逐行的日期另由 test_fallback_schedule 锁住
    assert {row.kind for row in rows} == set(get_args(MacroEventKind))
    assert all(row.tentative for row in rows if row.kind == "fomc")


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"local_time": "2027-01-27"}, "local_time"),
        ({"local_time": "2027-03-14T02:30"}, "不存在"),
        ({"local_time": "2027-01-27T14:00-05:00"}, "local_time"),
        ({"tz": "Nowhere/City"}, "Nowhere/City"),
        ({"verified_at": "2026-12-23T00:00:00"}, "verified_at"),
        ({"source_url": "http://x"}, "source_url"),
        ({"kind": "ism"}, "kind"),
    ],
)
def test_bad_fallback_rows_are_rejected(change: dict[str, Any], message: str) -> None:
    data = _packaged(FALLBACK_FILE)
    data["events"] = [data["events"][0] | change]
    with pytest.raises(RulesError, match=message):
        parse_calendar_fallback(json.dumps(data))


def test_duplicate_fallback_rows_are_rejected() -> None:
    data = _packaged(FALLBACK_FILE)
    data["events"] = [data["events"][0], data["events"][0]]
    with pytest.raises(RulesError, match="重复"):
        parse_calendar_fallback(json.dumps(data))
