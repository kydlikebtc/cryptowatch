"""环境变量配置：默认值、取值范围、报错不泄露取值。"""

import datetime as dt
from pathlib import Path

import pytest

from research.config import ConfigError, Settings, load_settings

NAMES = (
    "RESEARCH_DB_URL", "RESEARCH_DATA_DIR", "RESEARCH_FROM", "RESEARCH_SYMBOL",
    "RESEARCH_HTTP_PROXY", "RESEARCH_BACKFILL_RATE_SHARE",
)  # fmt: skip


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in NAMES:
        monkeypatch.delenv(name, raising=False)


def test_defaults_match_the_spec() -> None:
    settings = load_settings()
    assert settings.db_url == "sqlite:///data/research.db"
    assert settings.data_dir == Path("data/research")
    assert settings.runs_dir == Path("data/research/runs")
    assert settings.from_date == dt.date(2020, 1, 1)
    assert settings.from_ms == 1_577_836_800_000
    assert (settings.symbol, settings.http_proxy, settings.backfill_rate_share) == (
        "BTC",
        None,
        0.2,
    )


def test_values_come_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RESEARCH_FROM", "2021-03-24")
    monkeypatch.setenv("RESEARCH_SYMBOL", "ETH")
    monkeypatch.setenv("RESEARCH_HTTP_PROXY", "http://user:pw@127.0.0.1:7890")
    settings = load_settings()
    assert (settings.from_ms, settings.symbol) == (1_616_544_000_000, "ETH")
    assert settings.http_proxy is not None
    assert "7890" not in repr(settings), "代理地址可能带口令，不许随 repr 进日志"
    monkeypatch.setenv("RESEARCH_HTTP_PROXY", "  ")
    assert load_settings().http_proxy is None


def test_blank_is_the_same_as_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    unset = load_settings()
    for info in Settings.model_fields.values():
        monkeypatch.setenv(str(info.validation_alias), "")
    assert load_settings() == unset


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("RESEARCH_FROM", "昨天-secret"),
        ("RESEARCH_SYMBOL", "btc-secret"),
        ("RESEARCH_BACKFILL_RATE_SHARE", "0"),
        ("RESEARCH_BACKFILL_RATE_SHARE", "1.5"),
    ],
)
def test_bad_values_name_the_variable_but_not_the_value(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    monkeypatch.setenv(name, value)
    with pytest.raises(ConfigError, match=name) as excinfo:
        load_settings()
    assert "secret" not in str(excinfo.value)
