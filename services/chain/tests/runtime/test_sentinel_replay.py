"""哨兵回放：副本上重跑与线上逐条一致、可重复、旧契约可读、不写副本以外的库（P6 规格 4.3）。"""

from __future__ import annotations

import json
import logging
import shutil
import zlib
from pathlib import Path
from typing import Any

import pytest

from chain.domain import BudgetMinute
from chain.runtime import cli
from chain.runtime.archive_reader import ArchiveError, ArchiveReader
from chain.runtime.sentinel_feed import Feed, FeedCfg, TradeWindows, tier_of
from chain.runtime.tuning import DAY_MS, HOUR_MS, MINUTE_MS, S_MS
from chain.sentinel import FillSpan
from chain.testing import NOW_MS, MemoryChainStore
from contract import HlPositionsBlock
from contract.samples.chain_ladder_sample import build_chain_ladder_block

from .replay_rig import (
    CFG,
    HL,
    QUIET,
    WINDOW_MS,
    Station,
    big_cell,
    busy_hour,
    rewrite,
    smart,
    with_smart,
)

LADDER = build_chain_ladder_block()
FEED = FeedCfg(symbol="BTC", fast_ms=MINUTE_MS, slow_ms=5 * MINUTE_MS, stale_cycles=3.0)


@pytest.fixture
def live(tmp_path: Path) -> Path:
    return tmp_path / "live"


@pytest.fixture
def copies(tmp_path: Path) -> Path:
    folder = tmp_path / "copies"
    folder.mkdir()
    return folder


@pytest.fixture(autouse=True)
def env(monkeypatch: pytest.MonkeyPatch, live: Path) -> None:
    for name, value in {
        "RELAY_INGEST_SECRET": "unit-test-secret",
        "RELAY_INGEST_URL": "http://relay.test:8081",
        "CHAIN_DB_URL": f"sqlite:///{live / 'chain.db'}",
        "CHAIN_MARKET_DB_URL": "",
        "CHAIN_RULES_DIR": "",
    }.items():
        monkeypatch.setenv(name, value)


def copy_of(station: Station, copies: Path) -> tuple[Path, Path]:
    """关掉线上再复制：关库时 WAL 已经并回主文件。"""
    station.close()
    return (
        Path(shutil.copy(station.archive_db, copies / "archive.db")),
        Path(shutil.copy(station.chain_db, copies / "chain.db")),
    )


def run(copies: Path, *extra: str, name: str = "report.json") -> dict[str, Any]:
    out = copies / name
    argv = [
        "sentinel-replay", "--archive", str(copies / "archive.db"),
        "--chain-db", str(copies / "chain.db"), "--out", str(out), *extra,
    ]  # fmt: skip
    assert cli.main(argv) == cli.EXIT_OK
    body: dict[str, Any] = json.loads(out.read_text(encoding="utf-8"))
    return body


# ---------------------------------------------------------------- 与线上一致、可重复
def test_a_replayed_hour_matches_what_the_service_reported(live: Path, copies: Path) -> None:
    station = Station(live)
    busy_hour(station)
    online = station.events()
    rules = {event.rule_id for event in online}
    assert {"hl_smart_move", "cex_tilt_consensus", "big_taker_trade"} <= rules
    assert any(line.startswith("重启后发现") for event in online for line in event.lines)
    copy_of(station, copies)

    report = run(copies)
    assert report["online"]["diffs"] == []
    assert report["online"]["same"] == len(online) == len(report["events"])
    assert [e["id"] for e in report["events"]] == [e.id for e in online]
    assert [b["handled"] for b in report["breaks"]] == ["resumed"]
    assert report["rounds"] == {"total": 55, "full": 55, "mid": 0, "coarse": 0}
    pushed = {e.id for e in station.pushed}
    assert {e["id"] for e in report["events"] if not e["silent"]} == pushed


def test_data_health_and_silent_events_match_too(live: Path, copies: Path) -> None:
    """限流次数、排行榜与市场库的状况都得从副本里还原；冷启动那一轮的历史状态线上不外推，回放要标出来。"""
    station = Station(live)
    station.store.upsert_big_trades([big_cell(NOW_MS - 20 * MINUTE_MS)])  # 第一轮就看得到的旧窗口
    board_ok_ms = NOW_MS - 3 * HOUR_MS + 12 * MINUTE_MS

    def health(minute: int) -> HlPositionsBlock:
        changes: dict[str, dict[str, Any]] = {
            "market.db": {"ok": minute < 3},
            "hyperliquid.leaderboard": {"last_ok_ms": board_ok_ms},
        }
        rows = (h.model_copy(update=changes.get(h.source, {})) for h in QUIET.data_health)
        return QUIET.model_copy(update={"data_health": tuple(rows)})

    for minute in range(20):
        if minute == 7:  # 六分那一分钟走完才落库
            row = BudgetMinute(NOW_MS + 6 * MINUTE_MS, 100, 100, {}, 2, 0)
            station.store.upsert_budget_minutes([row])
        station.round(NOW_MS + minute * MINUTE_MS, health(minute))
    online = station.events()
    keys = {e.dedup_key.split(":")[1] for e in online if e.rule_id == "chain_data_health"}
    assert keys == {"hl_429", "leaderboard", "market_db"}
    pushed = {e.id for e in station.pushed}
    assert pushed != {e.id for e in online}
    copy_of(station, copies)

    report = run(copies)
    assert (report["online"]["diffs"], report["online"]["same"]) == ([], len(online))
    assert {e["id"] for e in report["events"] if not e["silent"]} == pushed


def test_a_sleep_restarts_the_clocks_in_the_replay_too(live: Path, copies: Path) -> None:
    """市场库刚坏两分钟就睡了十一分钟：线上从醒来重新计时、没有报，回放也不能多报一条。"""
    station = Station(live)
    rows = (
        h.model_copy(update={"ok": False}) if h.source == "market.db" else h
        for h in QUIET.data_health
    )
    broken = QUIET.model_copy(update={"data_health": tuple(rows)})
    station.round(NOW_MS)
    for minute in (1, 2, 13, 14):
        station.round(NOW_MS + minute * MINUTE_MS, broken)
    assert station.events() == ()
    copy_of(station, copies)

    report = run(copies)
    assert len(report["breaks"]) == 1
    assert (report["events"], report["online"]["diffs"]) == ([], [])


def confirm_liq(station: Station, now_ms: int, first_ago_ms: int, last_ago_ms: int) -> str:
    """在 `now_ms` 那一轮确认一条强平，成交在多久之前；返回不带标记的去重键。"""
    base = HL.liq_events[0]
    event = base.model_copy(update={"id": f"{base.addr_id}:{now_ms}", "ts_ms": now_ms - 20 * S_MS})
    station.spans = {event.id: FillSpan(now_ms - first_ago_ms, now_ms - last_ago_ms)}
    station.round(now_ms, QUIET.model_copy(update={"liq_events": (event,)}))
    return f"hl_whale_liq:{event.id}"


def test_a_late_liquidation_is_one_difference_not_two(live: Path, copies: Path) -> None:
    """线上记成迟到的强平，回放不知道成交时刻：两边配成一条，报告看得出差在标记与时段那一行。"""
    station = Station(live)
    station.round(NOW_MS)
    key = confirm_liq(station, NOW_MS + MINUTE_MS, 3 * HOUR_MS, 2 * HOUR_MS)
    assert [e.dedup_key for e in station.events()] == [f"{key}:late"]
    copy_of(station, copies)

    report = run(copies)
    [diff] = report["online"]["diffs"]
    assert (diff["kind"], [r["code"] for r in diff["reasons"]]) == ("changed", ["fill_time"])
    assert diff["fields"]["dedup_key"] == {"replay": key, "online": f"{key}:late"}
    assert report["rules"]["hl_whale_liq"] == {"replay": 1, "online": 1, "differing": 1}
    assert any("fill_time" in note for note in report["notes"])


def test_a_liquidation_found_right_after_a_nap_names_both_extra_lines(
    live: Path, copies: Path
) -> None:
    """睡二十分钟、醒来第一轮就确认：线上多一行实际时段，回放把断档当重启、多一行说明，都要有交代。"""
    station = Station(live)
    for minute in range(3):
        station.round(NOW_MS + minute * MINUTE_MS)
    confirm_liq(station, NOW_MS + 22 * MINUTE_MS, 19 * MINUTE_MS, 18 * MINUTE_MS)
    copy_of(station, copies)

    [diff] = run(copies)["online"]["diffs"]
    lines = diff["fields"]["lines"]
    assert any(line.startswith("重启后发现") for line in lines["replay"])
    assert any(line.startswith("实际强平在") for line in lines["online"])
    assert [r["code"] for r in diff["reasons"]] == ["fill_time", "resume_note"]


def test_two_replays_of_the_same_copy_are_byte_identical(live: Path, copies: Path) -> None:
    station = Station(live)
    busy_hour(station)
    copy_of(station, copies)
    first, second = run(copies, name="1.json"), run(copies, name="2.json")
    assert (copies / "1.json").read_bytes() == (copies / "2.json").read_bytes()
    assert first["digest"] == second["digest"]
    text = (copies / "1.json").read_text(encoding="utf-8")
    assert str(copies) not in text


def test_the_live_store_is_never_opened_and_nothing_is_published(
    live: Path, copies: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    station = Station(live)
    busy_hour(station, minutes=15)
    copy_of(station, copies)
    before = station.chain_db.read_bytes(), station.archive_db.read_bytes()
    opened: list[str] = []
    monkeypatch.setattr("chain.runtime.commands.open_store", opened.append)
    monkeypatch.setattr("chain.runtime.commands.open_store_for_reading", opened.append)
    monkeypatch.setattr("chain.runtime.commands.build_publisher", lambda *_a: pytest.fail("发布了"))
    archive_before = (copies / "archive.db").read_bytes()
    run(copies)
    assert opened == []
    assert (station.chain_db.read_bytes(), station.archive_db.read_bytes()) == before
    assert (copies / "archive.db").read_bytes() == archive_before


def test_events_reported_before_the_window_still_deduplicate(live: Path, copies: Path) -> None:
    """从中间开始放：窗口之前报过的不能再报一遍，它们也不算回放的产出。"""
    station = Station(live)
    seen = with_smart(smart(NOW_MS + 30_000))
    for minute in range(12):
        station.round(NOW_MS + minute * MINUTE_MS, seen if minute else QUIET)
    copy_of(station, copies)
    report = run(copies, "--from", "2026-12-23T00:05", "--to", "2026-12-23T00:10")
    assert report["rounds"]["total"] == 6
    assert report["seeded_events"] >= 1
    assert [e for e in report["events"] if e["rule_id"] == "hl_smart_move"] == []


def test_rounds_after_the_store_copy_are_left_out(live: Path, copies: Path) -> None:
    """归档比链上库晚复制：没有大额成交、也没有线上事件可比的那几轮不放，并在说明里写明。"""
    station = Station(live)
    for minute in range(5):
        station.round(NOW_MS + minute * MINUTE_MS)
    for minute in range(5, 9):
        station.publish("hl_positions", QUIET.model_copy(update={"as_of_ms": minute}),
                        NOW_MS + minute * MINUTE_MS)  # fmt: skip
    copy_of(station, copies)
    report = run(copies)
    assert report["rounds"]["total"] == 5
    assert "链上库副本只到" in report["notes"][-1]


# ---------------------------------------------------------------- 归档里的旧版本与坏行
def test_blocks_written_by_an_older_contract_are_still_read(live: Path, copies: Path) -> None:
    station = Station(live)
    station.round(NOW_MS)
    station.close()
    rewrite(station.archive_db, "UPDATE block_history SET schema_version = 'hl_positions-1.0'")
    reader = ArchiveReader(station.archive_db)
    [entry] = reader.entries("hl_positions")
    assert entry.schema_version == "hl_positions-1.0"
    block = reader.load("hl_positions", NOW_MS, HlPositionsBlock)
    assert block == QUIET.model_copy(update={"as_of_ms": NOW_MS})
    reader.close()


def test_a_corrupt_row_is_skipped_and_counted(live: Path, copies: Path) -> None:
    station = Station(live)
    for minute in range(4):
        station.round(NOW_MS + minute * MINUTE_MS)
    copy_of(station, copies)
    bad_ms = NOW_MS + 2 * MINUTE_MS
    rewrite(
        copies / "archive.db",
        "UPDATE block_history SET body = X'00' WHERE block = 'hl_positions' AND generated_ms = ?",
        bad_ms,
    )
    report = run(copies)
    assert report["rounds"]["total"] == 4
    assert report["archive"]["hl_positions"]["unreadable"] == 1


@pytest.mark.parametrize("payload", [b"{}", b"[]", b"not json", b'{"payload": {}}'])
def test_content_that_does_not_fit_the_model_is_skipped(live: Path, payload: bytes) -> None:
    station = Station(live)
    station.round(NOW_MS)
    station.close()
    body = zlib.compress(payload)
    rewrite(station.archive_db, "UPDATE block_history SET body = ?", body)
    reader = ArchiveReader(station.archive_db)
    assert reader.load("hl_positions", NOW_MS, HlPositionsBlock) is None
    assert reader.load("hl_positions", NOW_MS + 1, HlPositionsBlock) is None  # 没有这一份，不算坏
    assert reader.unreadable["hl_positions"] == 1
    reader.close()


def test_a_missing_or_foreign_file_is_reported(tmp_path: Path) -> None:
    with pytest.raises(ArchiveError, match="不存在"):
        ArchiveReader(tmp_path / "none.db")
    other = tmp_path / "other.db"
    rewrite(other, "CREATE TABLE something (a INTEGER)")
    reader = ArchiveReader(other)
    with pytest.raises(ArchiveError, match="读不了"):
        reader.entries("hl_positions")
    reader.close()


# ---------------------------------------------------------------- 拒绝不是副本的路径
@pytest.mark.parametrize("which", ["archive.db", "chain.db"])
def test_paths_next_to_the_live_store_are_refused(
    live: Path, copies: Path, which: str, caplog: pytest.LogCaptureFixture
) -> None:
    station = Station(live)
    station.round(NOW_MS)
    paths = dict(zip(("archive.db", "chain.db"), copy_of(station, copies), strict=True))
    paths[which] = live / which
    before = (live / which).read_bytes()
    argv = ["sentinel-replay", "--archive", str(paths["archive.db"]),
            "--chain-db", str(paths["chain.db"])]  # fmt: skip
    assert cli.main(argv) == cli.EXIT_FAILED
    assert "复制到临时目录" in caplog.text or any(
        "复制到临时目录" in str(vars(r).get("ctx")) for r in caplog.records
    )
    assert (live / which).read_bytes() == before


def test_a_link_to_the_live_store_is_refused(live: Path, copies: Path) -> None:
    station = Station(live)
    station.round(NOW_MS)
    archive, chain_db = copy_of(station, copies)
    chain_db.unlink()
    chain_db.hardlink_to(station.chain_db)
    argv = ["sentinel-replay", "--archive", str(archive), "--chain-db", str(chain_db)]
    assert cli.main(argv) == cli.EXIT_FAILED


def test_bad_arguments_and_an_empty_window(live: Path, copies: Path) -> None:
    station = Station(live)
    station.round(NOW_MS)
    archive, chain_db = copy_of(station, copies)
    base = ["sentinel-replay", "--archive", str(archive), "--chain-db", str(chain_db)]
    assert cli.main([*base, "--from", "2030-01-01"]) == cli.EXIT_FAILED
    assert cli.main([*base[:-1], str(copies / "none.db")]) == cli.EXIT_FAILED
    assert not (copies / "none.db").exists()  # 打开不存在的库会顺手建一个空的
    bad = copies / "bad.json"
    bad.write_text("{}")
    assert cli.main([*base, "--rules", str(bad)]) == cli.EXIT_CONFIG
    with pytest.raises(SystemExit):
        cli.main([*base, "--from", "昨天"])


def test_times_without_a_zone_are_utc() -> None:
    parse = cli.build_parser().parse_args
    base = ["sentinel-replay", "--archive", "a", "--chain-db", "b"]
    assert parse([*base, "--from", "2026-12-23T00:00"]).start_ms == NOW_MS
    assert parse([*base, "--to", "2026-12-23T08:00+08:00"]).end_ms == NOW_MS
    assert (parse(base).start_ms, parse(base).end_ms) == (None, None)


# ---------------------------------------------------------------- 轮次、新鲜度、断档、抽稀
def feed_of(live: Path, minutes: list[int]) -> tuple[Station, ArchiveReader, Feed]:
    station = Station(live)
    for minute in minutes:
        station.round(NOW_MS + minute * MINUTE_MS)
    reader = ArchiveReader(station.archive_db)
    return station, reader, Feed(reader, station.store, FEED)


def test_a_long_gap_is_a_break_and_a_short_one_is_not(live: Path) -> None:
    station, reader, feed = feed_of(live, [0, 1, 4, 8])  # 3 个周期算正常，4 个算断档
    assert [r.is_break for r in feed.rounds()] == [False, False, False, True]
    assert next(feed.rounds()).gap_ms is None
    reader.close()
    station.close()


def test_a_block_is_used_until_it_goes_stale(live: Path) -> None:
    station, reader, _ = feed_of(live, [0])
    feed = Feed(reader, station.store, FEED)
    assert feed.usable("hl_positions", NOW_MS + 3 * MINUTE_MS) is not None
    assert feed.usable("hl_positions", NOW_MS + 3 * MINUTE_MS + 1) is None
    assert feed.usable("hl_positions", NOW_MS - 1) is None
    reader.close()
    station.close()


def test_tiers_follow_the_age_of_the_newest_row() -> None:
    assert tier_of(NOW_MS - 7 * DAY_MS, NOW_MS) == "full"
    assert tier_of(NOW_MS - 7 * DAY_MS - 1, NOW_MS) == "mid"
    assert tier_of(NOW_MS - 30 * DAY_MS, NOW_MS) == "mid"
    assert tier_of(NOW_MS - 30 * DAY_MS - 1, NOW_MS) == "coarse"


def test_thinned_stretches_are_counted_and_only_give_baselines(live: Path, copies: Path) -> None:
    """每小时一份的段落相邻两轮隔了超过 30 分钟：变化型规则不出事件，报告写明各档有几轮。"""
    station = Station(live)
    old = NOW_MS - 40 * DAY_MS
    for hour in range(3):
        at = old + hour * HOUR_MS
        station.round(at, with_smart(*(smart(at - MINUTE_MS, i) for i in range(hour))))
    station.round(NOW_MS)
    copy_of(station, copies)
    report = run(copies)
    assert report["rounds"] == {"total": 4, "full": 1, "mid": 0, "coarse": 3}
    assert {b["handled"] for b in report["breaks"]} == {"baseline"}
    assert [e for e in report["events"] if e["rule_id"] == "hl_smart_move"] == []
    assert "每小时一份" in report["notes"][0]


@pytest.mark.parametrize(("age_days", "tier", "kept"), [(10, "mid", 12), (40, "coarse", 1)])
def test_thinned_rounds_follow_the_positions_block(
    live: Path, copies: Path, age_days: int, tier: str, kept: int
) -> None:
    """抽稀是每个块各留一格里的第一份，内容不变的块本来就稀，几个块留下的时刻对不齐。

    取并集会多出「HL 块还是旧内容」的假轮次：上一轮被推近，下一轮的新动作就被当成旧闻丢掉。
    """
    station = Station(live)
    old = NOW_MS - age_days * DAY_MS
    late = smart(old + 12 * MINUTE_MS + 30 * S_MS)  # 12:30 成交，14 分那一轮才确认
    for minute in range(60):
        station.round(old + minute * MINUTE_MS, with_smart(late) if minute >= 14 else QUIET)
    assert [e.ts_ms for e in station.events() if e.rule_id == "hl_smart_move"] == [
        old + 14 * MINUTE_MS
    ]
    station.round(NOW_MS)
    assert station.thin(NOW_MS) > 0
    copy_of(station, copies)

    report = run(copies)
    assert report["rounds"][tier] == kept
    moves = [e["ts_ms"] for e in report["events"] if e["rule_id"] == "hl_smart_move"]
    assert moves == ([old + 15 * MINUTE_MS] if tier == "mid" else [])
    [diff] = [d for d in report["online"]["diffs"] if d["rule_id"] == "hl_smart_move"]
    assert diff["reasons"][0]["code"] == "thinned"


def test_thinned_rounds_without_positions_are_still_replayed(live: Path, copies: Path) -> None:
    """HL 那几轮没有产出：别的块能证明那一轮跑过，抽稀之后也不能丢。"""
    station = Station(live)
    old = NOW_MS - 10 * DAY_MS
    station.round(old)
    for minute in range(5, 20):
        ladder = LADDER.model_copy(update={"price": 97_000.0 + minute})  # 真实的块每轮都不同
        station.publish("chain_ladder", ladder, old + minute * MINUTE_MS)
    station.round(NOW_MS)
    station.thin(NOW_MS)
    copy_of(station, copies)
    assert run(copies)["rounds"]["mid"] == 4


def test_the_trade_window_is_only_read_once_per_window() -> None:
    store = MemoryChainStore()
    store.upsert_big_trades([big_cell(NOW_MS + MINUTE_MS), big_cell(NOW_MS + WINDOW_MS)])
    windows = TradeWindows(store, "BTC", 60 * S_MS)
    before = windows.at(NOW_MS + WINDOW_MS + MINUTE_MS - 1, WINDOW_MS)
    window = windows.at(NOW_MS + WINDOW_MS + MINUTE_MS, WINDOW_MS)
    assert (before.end_ms, window.end_ms) == (NOW_MS, NOW_MS + WINDOW_MS)
    assert [cell.open_ms for cell in window.cells] == [NOW_MS + MINUTE_MS]
    assert windows.at(NOW_MS + 2 * WINDOW_MS, WINDOW_MS) is window


# ---------------------------------------------------------------- 另一份规则
def test_another_rule_file_runs_side_by_side(live: Path, copies: Path) -> None:
    station = Station(live)
    busy_hour(station)
    copy_of(station, copies)
    raw = CFG.model_dump(mode="json")
    raw["rule_version"] = "chain-sentinel-rules-trial"
    raw["rules"]["hl_smart_move"]["enabled"] = False
    raw["rules"]["big_taker_trade"]["params"]["min_usd"] = 1e12
    trial = copies / "trial.json"
    trial.write_text(json.dumps(raw), encoding="utf-8")

    report = run(copies, "--rules", str(trial))
    compared = report["rules_compare"]
    assert compared["rule_version"] == "chain-sentinel-rules-trial"
    by_rule = {d["rule_id"]: d["reasons"][0] for d in compared["diffs"]}
    assert by_rule["hl_smart_move"]["code"] == "rule_off"
    assert by_rule["big_taker_trade"]["code"] == "rule_settings"
    assert "min_usd" in by_rule["big_taker_trade"]["text"]
    assert compared["rules"]["hl_smart_move"]["other"] == 0
    assert compared["rules"]["hl_smart_move"]["current"] == 2
    assert compared["same"] == len(compared["events"])
    assert report["online"]["diffs"] == []  # 另一份规则不影响与线上的对照


def test_the_engine_stays_quiet_and_its_level_is_restored(
    live: Path, copies: Path, caplog: pytest.LogCaptureFixture
) -> None:
    station = Station(live)
    busy_hour(station, minutes=15)
    copy_of(station, copies)
    caplog.clear()
    held = logging.getLogger("sentinelkit").level
    run(copies)
    names = {record.getMessage() for record in caplog.records}
    assert "sentinel_event" not in names
    assert "sentinel_replay_done" in names
    assert logging.getLogger("sentinelkit").level == held


def test_the_sample_has_a_market_health_entry() -> None:
    """回放从 HL 块的健康条目里取只读市场库的状况；块里没有这一条，那条规则就没得判。"""
    assert {"market.db", "hyperliquid.leaderboard"} <= {h.source for h in HL.data_health}
