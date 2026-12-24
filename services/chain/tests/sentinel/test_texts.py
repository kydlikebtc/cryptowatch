"""文案写法：数量、金额、时刻、去重键里的价位。"""

from __future__ import annotations

import pytest

from chain.sentinel import texts

from .factories import MIN, NOW, H


def test_amounts() -> None:
    assert texts.fmt_m(5.0) == "$5.0M"
    assert texts.fmt_m(1_320.0) == "$1,320.0M"
    assert texts.fmt_m(None) == "—"
    assert texts.fmt_pnl(-640_000.0) == "-$640K"
    assert texts.fmt_pnl(2_160_000.0) == "+$2.2M"
    assert texts.fmt_pnl(120.4) == "+$120"
    assert texts.fmt_pnl(-999_960.0) == "-$1.0M"  # 不写成 $1,000K


def test_venue_names_are_spaced_before_chinese() -> None:
    assert [texts.venue_lead(v) for v in ("binance", "bybit", "okx")] == ["币安", "Bybit ", "OKX "]


def test_sizes_and_prices() -> None:
    assert texts.fmt_size(1_234.4, "BTC") == "1,234 BTC"
    assert texts.fmt_size(51.5, "BTC") == "51.50 BTC"
    assert texts.fmt_price(97_100.4) == "97,100"
    assert texts.fmt_price(None) == "—"
    assert texts.fmt_span(96_900.0, 97_400.0) == "96,900 – 97,400"


def test_percentages_without_sign() -> None:
    assert texts.fmt_share(62.4) == "62%"
    assert texts.fmt_share(52.34, 1) == "52.3%"
    assert texts.fmt_share(None) == "—"


@pytest.mark.parametrize(
    ("price", "key"), [(97_250.0, "97250"), (1_034_550.0, "1034550"), (0.5125, "0.5125")]
)
def test_price_keys_are_stable(price: float, key: str) -> None:
    assert texts.price_key(price) == key


def test_times_are_utc() -> None:
    assert texts.fmt_utc(NOW) == "12-23 08:02 UTC"
    quarter, midnight = 15 * MIN, NOW + 15 * H + 58 * MIN
    assert texts.fmt_utc_span(NOW, NOW + quarter) == "12-23 08:02 – 08:17 UTC"
    assert texts.fmt_utc_span(midnight - quarter, midnight) == "12-23 23:45 – 00:00 UTC"
