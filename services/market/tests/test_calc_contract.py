"""计算器签名约定：公开函数、参数名与返回类型在地基阶段定稿，实现方只填函数体。

实现落地后本测试仍然有效（它只检查签名，不调用函数）。
"""

from __future__ import annotations

import dataclasses
import importlib
import inspect

import pytest

from market.calc import types as calc_types

SIGNATURES: dict[str, dict[str, tuple[list[str], str]]] = {
    "kpi": {
        "wilder_atr": (["bars", "period"], "float | None"),
        "maxpain_pull": (["price", "atr_4h", "options", "rules"], "MaxpainPull | None"),
        "build_market_block": (["inputs", "rules"], "MarketBlock"),
    },
    "funding": {"funding_rows": (["inputs", "now_ms", "rules"], "tuple[FundingRow, ...]")},
    "oi": {"oi_rows": (["inputs", "now_ms", "rules", "tolerance_ms"], "tuple[OiRow, ...]")},
    "spot": {"spot_rows": (["inputs", "now_ms", "price", "rules"], "tuple[SpotRow, ...]")},
    "flow": {
        "flow_windows": (["inputs", "now_ms", "rules", "tolerance_ms"], "tuple[FlowWindow, ...]")
    },
    "basis": {"basis_info": (["inputs", "now_ms", "rules"], "BasisInfo")},
    "vp": {
        "vp_levels": (["bars", "bin_usd", "value_area_pct", "price"], "VpLevels | None"),
        "build_structure_block": (["inputs", "now_ms", "rules"], "StructureBlock"),
    },
    "options": {
        "black76_gamma": (["forward", "strike", "t_years", "iv"], "float"),
        "black76_delta": (["forward", "strike", "t_years", "iv", "call"], "float"),
        "build_options_block": (
            ["chain", "dvol", "now_ms", "rules", "rule_version"],
            "OptionsBlock",
        ),
    },
    "ladder": {
        "build_ladder_block": (
            ["price", "structure", "options", "derivatives", "rules", "rule_version", "extras"],
            "LadderBlock",
        ),
    },
    "macro": {"build_macro_block": (["inputs", "rules"], "MacroBlock")},
}


@pytest.mark.parametrize("module_name", list(SIGNATURES))
def test_calculator_signatures_are_stable(module_name: str) -> None:
    module = importlib.import_module(f"market.calc.{module_name}")
    assert set(module.__all__) == set(SIGNATURES[module_name])
    for name, (params, returns) in SIGNATURES[module_name].items():
        func = getattr(module, name)
        signature = inspect.signature(func)
        assert list(signature.parameters) == params, f"{module_name}.{name}"
        assert signature.return_annotation == returns, f"{module_name}.{name}"
        assert not inspect.iscoroutinefunction(func), "计算器必须是同步纯函数"
        assert func.__doc__, f"{module_name}.{name} 缺 docstring"


def test_input_bundles_are_frozen() -> None:
    assert set(calc_types.__all__) == {
        "MarketInputs", "FundingInputs", "OiInputs", "SpotInputs", "FlowInputs", "BasisInputs",
        "StructureInputs", "MacroInputs",
    }  # fmt: skip
    for name in calc_types.__all__:
        cls = getattr(calc_types, name)
        assert dataclasses.is_dataclass(cls)
        assert cls.__dataclass_params__.frozen, name  # type: ignore[union-attr]
        assert cls.__doc__
        assert "Attributes:" in cls.__doc__
