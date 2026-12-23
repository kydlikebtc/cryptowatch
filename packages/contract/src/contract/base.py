"""契约模型的公共基类与基础类型。

单位约定（全契约通用）：
- `*_ms`：UTC Unix 毫秒。
- `*_pct`：百分数，1.5 表示 1.5%。
- `*_m`：百万美元。
- `*_h` / `*_s` / `*_min`：小时 / 秒 / 分钟。
- `*_btc`：标的币数量（P1 只跑 BTC，字段名沿用规格里的 `_btc`）。
- 价格一律美元（USDT / USDC 按 1:1 视作美元）。
- P1 各块的数值字段缺数据时为 null（键必填）：前端显示「—」或「积累中」，不许显示 0。
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

Exchange = Literal["binance", "okx"]
"""交易所标识。"""

StageCode = Literal["PUMPING", "IGNITE", "STEALTH", "WASHOUT", "WATCH"]
"""阶段代码：暴拉中 / 点火 / 潜伏 / 洗盘 / 观察。"""

CrossPrio = Literal[1, 2, 3, 4]
"""双所标签优先级，4 最高。"""

Ms = Annotated[int, Field(ge=0, description="UTC Unix 毫秒")]
Score = Annotated[int, Field(ge=0, le=100, strict=True, description="0-100 的整数分")]
NonNegInt = Annotated[int, Field(ge=0, strict=True)]
PosFloat = Annotated[float, Field(gt=0)]
NonNegFloat = Annotated[float, Field(ge=0)]
Share = Annotated[float, Field(ge=0, le=1, description="占比，0-1 的小数（不是百分数）")]
Symbol = Annotated[
    str, Field(pattern=r"^[A-Z0-9]{1,20}$", description='标的 base 币种代号，大写，如 "BTC"')
]
ExpiryDate = Annotated[
    str,
    Field(
        pattern=r"^\d{4}-\d{2}-\d{2}$",
        description='期权交割日，ISO 日期（UTC），如 "2026-12-25"；Deribit 在当日 08:00 UTC 交割',
    ),
]
Tone = Literal["bullish", "bearish", "neutral", "caution"]
"""文案的情绪色调：偏多 / 偏空 / 中性 / 警示。前端只用它选颜色。"""


class FrozenModel(BaseModel):
    """所有契约模型的基类：不可变、禁止多余字段、禁止 NaN / Infinity。"""

    model_config = ConfigDict(
        frozen=True,
        extra="forbid",
        allow_inf_nan=False,
        validate_by_alias=True,
        validate_by_name=True,
        serialize_by_alias=True,
        # 带默认值的字段（ladder-1.1 为兼容 1.0 新增的键）序列化时恒有值：导出的 schema 里仍是必填。
        json_schema_serialization_defaults_required=True,
    )
