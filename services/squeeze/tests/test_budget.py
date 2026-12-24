"""启动自检：每一轮都注定超时、或注定记不下信号的配置，启动时就拒绝并说清楚怎么改。"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from common.clock import FixedClock
from contract import SqueezeRules
from squeeze import __main__ as cli
from squeeze import wiring
from squeeze.budget import check_scan_budget, check_stage_gap
from squeeze.config import ConfigError, Settings
from squeeze.domain import ScanLoad
from squeeze.testing import FakeCollector

NOW = 1_800_000_000_000


class _Metered(FakeCollector):
    """给得出限流开销估算的采集器替身。每个合约 4 个请求，速率与桶容量同真实默认值。"""

    rate_per_s: float = 2.5

    def scan_loads(self, symbols: int) -> tuple[ScanLoad, ...]:
        return (
            ScanLoad(group="light", cost=1.0, rate_per_s=1.0, burst=10.0),
            ScanLoad(group="data", cost=4 * symbols, rate_per_s=self.rate_per_s, burst=10.0),
        )


def _settings(**update: Any) -> Settings:
    secret = SecretStr("budget-test-secret")
    return Settings(RELAY_INGEST_SECRET=secret).model_copy(update=update)


def _events(caplog: pytest.LogCaptureFixture, name: str) -> list[dict[str, Any]]:
    return [vars(r)["ctx"] for r in caplog.records if r.getMessage() == name]


def test_default_interval_passes_quietly(
    rules: SqueezeRules, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    check_scan_budget((_Metered(name="binance"),), _settings(), rules)
    (ctx,) = _events(caplog, "scan_budget_checked")
    assert (ctx["exchange"], ctx["group"], ctx["min_s"], ctx["budget_s"]) == (
        "binance",
        "data",
        236.0,
        300.0,
    )
    assert ctx["symbols"] == 150
    assert _events(caplog, "scan_budget_tight") == []


async def test_shipped_defaults_start_without_a_warning(
    rules: SqueezeRules, caplog: pytest.LogCaptureFixture
) -> None:
    """真实的采集器 + 出厂限流、间隔与规则：必须能启动，也不该一启动就告警。"""
    caplog.set_level(logging.INFO)
    collectors = wiring.build_collectors(FixedClock(NOW))
    try:
        check_stage_gap(_settings(), rules.signals)
        check_scan_budget(collectors, _settings(), rules)
    finally:
        await wiring.close_collectors(collectors)
    checked = _events(caplog, "scan_budget_checked")
    assert [(e["exchange"], e["min_s"]) for e in checked] == [("binance", 236.0), ("okx", 148.0)]
    assert [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING] == []


def test_interval_too_short_is_refused_with_the_shortest_usable_one(rules: SqueezeRules) -> None:
    collectors = (_Metered(name="okx"), _Metered(name="binance"))
    with pytest.raises(ConfigError) as exc:
        check_scan_budget(collectors, _settings(interval_s=471), rules)
    message = str(exc.value)
    assert "SQUEEZE_INTERVAL_S" in message
    assert "472" in message
    assert "okx" in message
    assert "binance" in message
    assert "236" in message
    check_scan_budget(collectors, _settings(interval_s=472), rules)  # 报出来的数字真的能用


def test_little_headroom_only_warns(rules: SqueezeRules, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.WARNING)
    check_scan_budget((_Metered(name="binance"),), _settings(interval_s=580), rules)
    (ctx,) = _events(caplog, "scan_budget_tight")
    assert (ctx["exchange"], ctx["min_s"], ctx["budget_s"]) == ("binance", 236.0, 290.0)
    assert ctx["headroom_pct"] == 18.6
    caplog.clear()
    check_scan_budget(
        (_Metered(name="binance"),), _settings(interval_s=580, scan_budget_margin=0.1), rules
    )
    assert _events(caplog, "scan_budget_tight") == []


def test_fewer_symbols_make_a_shorter_interval_usable(rules: SqueezeRules) -> None:
    small = rules.model_copy(
        update={"prefilter": rules.prefilter.model_copy(update={"deep_scan_limit": 50})}
    )
    check_scan_budget((_Metered(name="binance"),), _settings(interval_s=300), small)


def test_collectors_without_an_estimate_are_skipped(rules: SqueezeRules) -> None:
    check_scan_budget((FakeCollector(name="binance"),), _settings(interval_s=1), rules)


def test_interval_beyond_the_stage_gap_is_refused(
    rules: SqueezeRules, caplog: pytest.LogCaptureFixture
) -> None:
    """每一轮都算中断 = 永远看不到「进入」= 一条信号都不会有。"""
    caplog.set_level(logging.WARNING)
    with pytest.raises(ConfigError, match="stage_gap_min"):
        check_stage_gap(_settings(interval_s=31 * 60), rules.signals)
    caplog.clear()
    check_stage_gap(_settings(interval_s=600), rules.signals)
    assert caplog.records == []
    check_stage_gap(_settings(interval_s=30 * 60), rules.signals)
    assert [r.getMessage() for r in caplog.records] == ["stage_gap_tight"]  # 漏一轮就算中断

    legacy = rules.signals.model_copy(update={"repeat_in_stage": True, "stage_gap_min": 0})
    check_stage_gap(_settings(interval_s=86_400), legacy)  # 旧规则不靠「进入」记信号


@pytest.mark.parametrize(("interval_s", "needle"), [(400, "472"), (3600, "stage_gap_min")])
async def test_build_app_refuses_before_touching_the_database(
    tmp_path: Path, interval_s: int, needle: str
) -> None:
    db = tmp_path / "squeeze.db"
    settings = _settings(interval_s=interval_s, db_url=f"sqlite:///{db}")
    async with httpx.AsyncClient() as client:
        with pytest.raises(ConfigError, match=needle):
            wiring.build_app(settings, (_Metered(name="binance"),), client, FixedClock(NOW))
    assert not db.exists()


def test_real_collectors_refuse_a_short_interval_from_the_command_line(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("RELAY_INGEST_SECRET", "budget-test-secret")
    monkeypatch.setenv("SQUEEZE_INTERVAL_S", "300")
    monkeypatch.chdir(tmp_path)
    assert cli.main(["run"]) == cli.EXIT_CONFIG
    assert not (tmp_path / "data").exists()
