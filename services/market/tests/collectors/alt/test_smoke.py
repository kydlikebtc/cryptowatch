"""冒烟脚本：用录制响应回放跑通整条路径，并确认失败被收进摘要而不是抛出。"""

from __future__ import annotations

from typing import Any

import httpx
import pytest
import respx

from common.clock import FixedClock
from market.collectors.alt import smoke
from market.config import Settings

HL = "https://api.hyperliquid.xyz/info"
DERIBIT = "https://www.deribit.com/api/v2/public"
LLAMA = "https://stablecoins.llama.fi/stablecoincharts/all"


def _mock_all(load_fixture: Any) -> None:
    respx.post(HL).respond(json=load_fixture("hyperliquid", "metaAndAssetCtxs"))
    respx.get(f"{DERIBIT}/get_book_summary_by_currency").respond(
        json=load_fixture("deribit", "get_book_summary_by_currency_BTC_option")
    )
    respx.get(f"{DERIBIT}/get_instruments").respond(
        json=load_fixture("deribit", "get_instruments_BTC_option")
    )
    respx.get(f"{DERIBIT}/get_volatility_index_data").respond(
        json=load_fixture("deribit", "get_volatility_index_data_BTC_60")
    )
    respx.get(LLAMA).respond(json=load_fixture("defillama", "stablecoincharts_all"))


@respx.mock
async def test_run_all_summaries(settings: Settings, load_fixture: Any, now_ms: int) -> None:
    _mock_all(load_fixture)
    # 录制时刻之后 3 小时：19DEC26（08:00 UTC 交割）已到期，应从链里剔除。
    later = FixedClock(now_ms + 3 * 3_600_000)
    hl, deribit, llama = await smoke.run_all(settings, clock=later)

    assert (hl["venue"], hl["ok"], hl["health"]["ok"]) == ("hyperliquid", True, True)
    assert hl["funding_8h_pct"] == pytest.approx(0.01)
    # 冒烟摘要与入库的快照同口径（单边）：接口原值 47,140.85 BTC 的一半
    assert hl["oi_base"] == pytest.approx(23570.43, abs=0.01)
    assert hl["oi_usd_bn"] == pytest.approx(1.107, abs=1e-3)

    assert (deribit["venue"], deribit["ok"]) == ("deribit", True)
    assert (deribit["quotes"], deribit["expiries"]) == (190, 11)
    assert deribit["contract_sizes"] == [1.0]
    assert deribit["nearest_expiry"] == "2026-12-20"
    assert deribit["dvol"] == 67.32

    assert (llama["venue"], llama["ok"]) == ("defillama", True)
    assert (llama["points"], llama["last_day"]) == (14, "2026-12-19")
    assert llama["total_usd_bn"] == pytest.approx(281.1, abs=0.5)
    assert llama["change_7d_pct"] is not None


@respx.mock
async def test_failures_are_reported_not_raised(settings: Settings, clock: FixedClock) -> None:
    respx.post(HL).mock(side_effect=httpx.ConnectError("down"))
    respx.get(url__startswith=DERIBIT).respond(status_code=400, json={"error": {"code": -32602}})
    respx.get(LLAMA).respond(json=[])
    summaries = await smoke.run_all(settings, clock=clock)
    assert [s["ok"] for s in summaries] == [False, False, False]
    assert [s["error"].split(":")[0] for s in summaries] == [
        "HttpRequestError",
        "HttpStatusError",
        "ResponseFormatError",
    ]
    assert summaries[0]["health"]["ok"] is False


@respx.mock
async def test_short_history_has_no_weekly_change(
    settings: Settings, load_fixture: Any, clock: FixedClock
) -> None:
    _mock_all(load_fixture)
    respx.get(LLAMA).respond(json=load_fixture("defillama", "stablecoincharts_all")[-3:])
    summaries = await smoke.run_all(settings, clock=clock)
    assert summaries[2]["change_7d_pct"] is None


@respx.mock
def test_main_exit_codes(
    clean_env: pytest.MonkeyPatch,
    load_fixture: Any,
    clock: FixedClock,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert smoke.main(clock=clock) == 2  # 缺 RELAY_INGEST_SECRET

    clean_env.setenv("RELAY_INGEST_SECRET", "alt-smoke-test")
    clean_env.setenv("MARKET_HTTP_MAX_RETRIES", "0")
    _mock_all(load_fixture)
    assert smoke.main(clock=clock) == 0
    assert "smoke_summary" in capsys.readouterr().out

    respx.post(HL).respond(status_code=500)
    assert smoke.main(clock=clock) == 1
