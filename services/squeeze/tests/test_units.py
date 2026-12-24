"""倍数前缀换算与两所价差。"""

import pytest

from squeeze.units import contract_multiplier, price_diff_pct


@pytest.mark.parametrize(
    ("inst_id", "sym", "expected"),
    [
        ("BTCUSDT", "BTC", 1),
        ("BTC-USDT-SWAP", "BTC", 1),
        ("1000PEPEUSDT", "PEPE", 1_000),
        ("PEPE-USDT-SWAP", "PEPE", 1),
        ("1000000MOGUSDT", "MOG", 1_000_000),
        ("1MBABYDOGEUSDT", "BABYDOGE", 1_000_000),
        ("1MMUSDT", "M", 1_000_000),  # 币名本身以 M 开头：前缀是 1M，不是 1
        ("1000SATS-USDT-SWAP", "SATS", 1_000),
        ("1INCHUSDT", "1INCH", 1),  # 本来就以数字开头的币，不是倍数
        ("0G-USDT-SWAP", "0G", 1),
        ("XPEPEUSDT", "PEPE", 1),  # 认不出的前缀按 1 倍算
        ("DUPUSDC", "DUP", 1),
        ("0PEPEUSDT", "PEPE", 1),  # 倍数不能是 0
    ],
)
def test_multiplier_comes_from_the_prefix(inst_id: str, sym: str, expected: int) -> None:
    assert contract_multiplier(inst_id, sym) == expected


def test_prices_are_compared_per_coin() -> None:
    diff = price_diff_pct(
        "PEPE", binance=("1000PEPEUSDT", 0.004), okx=("PEPE-USDT-SWAP", 0.00000404)
    )
    assert diff == pytest.approx(1.0)
    # 倍数认错时价差极大，只会配不上对，不会误配。
    assert price_diff_pct("PEPE", binance=("XPEPEUSDT", 0.004), okx=("PEPE-USDT-SWAP", 4e-6)) < -99


def test_sign_follows_okx_over_binance() -> None:
    assert price_diff_pct("A", binance=("AUSDT", 1.0), okx=("A-USDT-SWAP", 1.1)) > 0
    assert price_diff_pct("A", binance=("AUSDT", 1.1), okx=("A-USDT-SWAP", 1.0)) < 0
