"""采集器配置：全部走环境变量，不硬编码。"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from squeeze.collectors.config import CollectorSettings


def test_defaults_are_conservative(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ("SQUEEZE_HTTP_PROXY", "SQUEEZE_HTTP_MAX_RETRIES"):
        monkeypatch.delenv(key, raising=False)
    s = CollectorSettings()
    assert s.http_proxy is None
    # 币安合约 REQUEST_WEIGHT 上限 2400/分钟，默认预算不超过一半。
    assert s.binance_weight_per_s * 60 <= 1200
    # /futures/data/* 上限 1000 次 / 5 分钟。
    assert s.binance_data_rps * 300 < 1000
    assert s.oi_hist_points >= 49
    assert s.klines_1d_bars >= 30
    assert s.klines_4h_bars >= 2
    assert s.binance_default_funding_interval_h == 8


def test_reads_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SQUEEZE_HTTP_PROXY", "socks5://127.0.0.1:7890")
    monkeypatch.setenv("SQUEEZE_HTTP_MAX_RETRIES", "5")
    monkeypatch.setenv("SQUEEZE_DEEP_CONCURRENCY", "3")
    s = CollectorSettings()
    assert s.http_proxy == "socks5://127.0.0.1:7890"
    assert s.http_max_retries == 5
    assert s.deep_concurrency == 3


def test_empty_proxy_means_none(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SQUEEZE_HTTP_PROXY", "")
    assert CollectorSettings().http_proxy is None


def test_is_frozen() -> None:
    s = CollectorSettings()
    with pytest.raises(ValidationError):
        s.http_max_retries = 9  # type: ignore[misc]


@pytest.mark.parametrize(
    "kwargs",
    [{"oi_hist_points": 10}, {"klines_1d_bars": 5}, {"http_max_retries": -1}, {"okx_rubik_rps": 0}],
)
def test_rejects_out_of_range(kwargs: dict[str, int]) -> None:
    with pytest.raises(ValidationError):
        CollectorSettings(**kwargs)  # type: ignore[arg-type]
