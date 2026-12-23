"""Black-76 希腊值：与已知数值、独立参考实现对照（规格 2 / 3.4）。"""

from __future__ import annotations

import math
from statistics import NormalDist

import pytest

from market.calc.options import black76_delta, black76_gamma

_N = NormalDist()


def _ref_d1(f: float, k: float, t: float, iv: float) -> float:
    return (math.log(f / k) + 0.5 * iv * iv * t) / (iv * math.sqrt(t))


def test_known_values_atm_one_year() -> None:
    # F = K = 100，T = 1，σ = 20% → d1 = 0.1；N(0.1) = 0.5398278373，φ(0.1) = 0.3969525475。
    assert black76_delta(100.0, 100.0, 1.0, 0.2, call=True) == pytest.approx(0.5398278373, abs=1e-9)
    assert black76_delta(100.0, 100.0, 1.0, 0.2, call=False) == pytest.approx(
        -0.4601721627, abs=1e-9
    )
    assert black76_gamma(100.0, 100.0, 1.0, 0.2) == pytest.approx(0.01984762737, abs=1e-10)


@pytest.mark.parametrize(
    ("f", "k", "t", "iv"),
    [
        (100.0, 110.0, 0.5, 0.3),
        (97_000.0, 100_000.0, 7 / 365, 0.55),
        (97_000.0, 80_000.0, 30 / 365, 0.8),
        (3_000.0, 3_500.0, 2.0, 1.2),
    ],
)
def test_matches_independent_reference(f: float, k: float, t: float, iv: float) -> None:
    d1 = _ref_d1(f, k, t, iv)
    assert black76_delta(f, k, t, iv, call=True) == pytest.approx(_N.cdf(d1), abs=1e-12)
    assert black76_delta(f, k, t, iv, call=False) == pytest.approx(_N.cdf(d1) - 1, abs=1e-12)
    assert black76_gamma(f, k, t, iv) == pytest.approx(
        _N.pdf(d1) / (f * iv * math.sqrt(t)), rel=1e-12
    )


@pytest.mark.parametrize("k", [80_000.0, 100_000.0, 125_000.0])
def test_put_and_call_share_the_same_gamma(k: float) -> None:
    f, t, iv, h = 100_000.0, 14 / 365, 0.6, 1.0
    gamma = black76_gamma(f, k, t, iv)
    for call in (True, False):
        up = black76_delta(f + h, k, t, iv, call=call)
        dn = black76_delta(f - h, k, t, iv, call=call)
        assert (up - dn) / (2 * h) == pytest.approx(gamma, rel=1e-5)
    # put-call 平价：Δcall − Δput = 1（贴现因子取 1）。
    parity = black76_delta(f, k, t, iv, call=True) - black76_delta(f, k, t, iv, call=False)
    assert parity == pytest.approx(1.0, abs=1e-12)


@pytest.mark.parametrize(("t", "iv"), [(0.0, 0.5), (-1.0, 0.5), (1.0, 0.0), (1.0, -0.2)])
def test_degenerate_inputs_fall_back_to_intrinsic(t: float, iv: float) -> None:
    assert black76_gamma(100.0, 90.0, t, iv) == 0.0
    assert black76_delta(100.0, 90.0, t, iv, call=True) == 1.0
    assert black76_delta(100.0, 110.0, t, iv, call=True) == 0.0
    assert black76_delta(100.0, 110.0, t, iv, call=False) == -1.0
    assert black76_delta(100.0, 90.0, t, iv, call=False) == 0.0


def test_non_positive_prices_are_safe() -> None:
    assert black76_gamma(0.0, 100.0, 1.0, 0.5) == 0.0
    assert black76_gamma(100.0, 0.0, 1.0, 0.5) == 0.0
    assert black76_delta(0.0, 100.0, 1.0, 0.5, call=True) == 0.0


def test_iv_is_a_decimal_not_a_percentage() -> None:
    # 把 55% 误传成 55 会让 Gamma 小几个数量级：两者必须明显不同，防止单位混用被悄悄吞掉。
    assert black76_gamma(100.0, 100.0, 1.0, 0.55) > 50 * black76_gamma(100.0, 100.0, 1.0, 55.0)
