"""规则文件的公共部分：基类、解析、读取。

每份规则文件一个模块：pydantic 模型（frozen，extra=forbid）+ 同名 JSON（包内默认）+ `load_*`。
JSON 里的键与模型字段一一对应；缺键、多键、类型不对、语义约束不满足都抛 `RuleFileError`。
"""

from __future__ import annotations

from importlib import resources
from pathlib import Path
from typing import Annotated, Final

from pydantic import Field, ValidationError

from chain.errors import RuleFileError
from common.logging import get_logger
from sentinelkit.rulemodel import NonNegInt, Pos, PosInt, RuleModel

__all__ = [
    "NonNeg",
    "NonNegInt",
    "Pct",
    "Pos",
    "PosInt",
    "RuleDoc",
    "RuleModel",
    "UnavailableText",
    "Unit",
    "load_rule_doc",
    "parse_rule_doc",
]

_log = get_logger(__name__)
_MAX_ERRORS_SHOWN: Final = 5

NonNeg = Annotated[float, Field(ge=0)]
Pct = Annotated[float, Field(ge=0, le=100)]
"""百分数阈值，0–100。"""
Unit = Annotated[float, Field(ge=0, le=1)]
"""占比阈值，0–1。"""


class RuleDoc(RuleModel):
    """一份规则文件的顶层模型。"""

    rule_version: str = Field(min_length=1, description="改动任何取值都要换版本号")


class UnavailableText(RuleModel):
    """一条「未接入」文案，原样进块的 `unavailable`。"""

    id: str = Field(min_length=1)
    title: str = Field(min_length=1)
    reason: str = Field(min_length=1)


def _problems(exc: ValidationError) -> list[str]:
    return [
        f"{'.'.join(str(part) for part in e['loc']) or '(整份)'}: {e['msg']}"
        for e in exc.errors(include_input=False, include_url=False, include_context=False)
    ]


def parse_rule_doc[M: RuleDoc](raw: str | bytes, model: type[M], name: str) -> M:
    """解析并校验一份规则 JSON。

    Args:
        name: 规则文件名，只用于日志与报错。

    Raises:
        RuleFileError: JSON 非法、字段不符合模型、或语义约束不满足。
    """
    try:
        return model.model_validate_json(raw)
    except ValidationError as exc:
        problems = _problems(exc)
        shown = problems[:_MAX_ERRORS_SHOWN]
        _log.error("chain_rules_invalid", file=name, error_count=len(problems), errors=shown)
        raise RuleFileError(
            f"规则文件 {name} 有误（共 {len(problems)} 处）: {'; '.join(shown)}"
        ) from exc


def load_rule_doc[M: RuleDoc](model: type[M], name: str, path: Path | None) -> M:
    """读取一份规则文件；`path` 为 None 时用包内默认的 `name`。

    Raises:
        RuleFileError: 文件读不到或内容有误。
    """
    try:
        raw = (
            resources.files("chain.rules").joinpath(name).read_bytes()
            if path is None
            else path.read_bytes()
        )
    except OSError as exc:
        _log.error("chain_rules_unreadable", file=name, path=str(path or ""), error=str(exc))
        raise RuleFileError(f"读不到规则文件 {path or name}: {exc}") from exc
    doc = parse_rule_doc(raw, model, name)
    _log.info("chain_rules_loaded", file=name, rule_version=doc.rule_version, path=str(path or ""))
    return doc
