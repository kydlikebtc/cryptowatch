"""宏观哨兵走原来的推送链路：提醒（warn）默认外推、总结（info）默认不推；本组的开关有效。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from contract import SentinelEvent, sentinel_event_id
from market.config import Settings
from market.notify.dispatcher import should_send
from market.rules.macro_sentinels import (
    DEFAULT_MACRO_SENTINEL_RULES_FILE,
    combined_cfg,
    load_macro_sentinel_rules,
)
from market.runtime import cli
from market.runtime.testing import ManualClock
from market.runtime.tuning import Tuning
from market.runtime.wiring import load_p2_rules
from market.sentinel.types import ChannelCfg, EngineCfg
from market.storage.repo import MarketRepo

from .conftest import RELAY, SECRET
from .test_notify_ops import FakeDispatcher

ANY = ChannelCfg(min_severity=None, cats=None)
RULES = Path(__file__).parents[2] / "src/market/rules" / DEFAULT_MACRO_SENTINEL_RULES_FILE


def event(rule_id: str, severity: Any) -> SentinelEvent:
    key = f"{rule_id}:1"
    return SentinelEvent(
        id=sentinel_event_id(key, 1), ts_ms=1, cat="market", rule_id=rule_id, rule_version="v",
        dir=0, severity=severity, price=None, title="标题", lines=(), context=None, kv=(),
        dedup_key=key,
    )  # fmt: skip


@pytest.fixture
def settings(clean_env: pytest.MonkeyPatch) -> Settings:
    clean_env.setenv("RELAY_INGEST_SECRET", SECRET)
    clean_env.setenv("RELAY_INGEST_URL", RELAY)
    return Settings()


def quiet_file(folder: Path) -> Path:
    """`macro_upcoming` 关掉外推的规则文件。"""
    data = json.loads(RULES.read_text(encoding="utf-8"))
    data["rules"]["macro_upcoming"]["notify"] = False
    path = folder / "macro.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_the_reminder_is_pushed_and_the_summary_is_not_by_default(
    settings: Settings, sentinel_cfg: EngineCfg
) -> None:
    cfg = combined_cfg(sentinel_cfg, load_macro_sentinel_rules(sentinel_cfg))
    floor = settings.notify_min_severity
    assert should_send(event("macro_upcoming", "warn"), ANY, floor, cfg)
    assert not should_send(event("macro_reaction", "info"), ANY, floor, cfg)
    assert should_send(event("macro_reaction", "info"), ANY, "info", cfg)


def test_the_running_dispatcher_honours_the_switch_in_the_macro_file(
    settings: Settings, repo: MarketRepo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    seen: list[EngineCfg] = []

    def build(s: Any, store: Any, cfg: EngineCfg, clock: Any) -> FakeDispatcher:
        seen.append(cfg)
        return FakeDispatcher()

    monkeypatch.setattr(cli, "build_dispatcher", build)
    quiet = settings.model_copy(update={"macro_sentinel_rules_path": quiet_file(tmp_path)})
    clock = ManualClock(1)
    for used in (settings, quiet):
        assert cli._notify_runner(used, repo, load_p2_rules(used), clock, Tuning()) is not None
    usual, silenced = seen
    assert should_send(event("macro_upcoming", "warn"), ANY, "warn", usual)
    assert not should_send(event("macro_upcoming", "warn"), ANY, "warn", silenced)
    assert usual.rule_version == load_p2_rules(settings).sentinels.rule_version
    assert set(load_p2_rules(settings).sentinels.rules) < set(usual.rules)  # 主规则照旧都在
