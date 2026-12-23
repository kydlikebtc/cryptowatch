"""规则模型的基类与常用取值约束：各服务的规则文件模型都建立在它们上面。"""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

__all__ = ["NonNegInt", "Pos", "PosInt", "RuleModel"]

Pos = Annotated[float, Field(gt=0)]
PosInt = Annotated[int, Field(gt=0)]
NonNegInt = Annotated[int, Field(ge=0)]


class RuleModel(BaseModel):
    """规则模型基类：不可变、禁止多余字段。"""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)
