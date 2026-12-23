"""规则文件的读取与版本哈希。阈值、参数、权重全部走这里的 JSON，不写在代码里。

每种规则的模型与语义校验在各自的模块（`factors.spec`、`scorer.model`、`outcomes`、`pivots.models`）；
这里只负责三件事：找到文件（包内默认 / 外部覆盖）、解析成字典、算配置哈希。
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from importlib import resources
from pathlib import Path
from typing import Any, Final

from pydantic import BaseModel, ValidationError

from common.logging import get_logger

__all__ = [
    "CONFIG_HASH_LEN",
    "RulesError",
    "canonical_json",
    "config_hash",
    "ensure",
    "parse_json",
    "read_rules",
    "validate_model",
]

_log = get_logger(__name__)

CONFIG_HASH_LEN: Final = 12
_MAX_ERRORS_SHOWN: Final = 5


class RulesError(Exception):
    """规则文件读不到、不是合法 JSON、或不符合模型 / 语义约束。"""


def parse_json(raw: str | bytes, *, name: str) -> dict[str, Any]:
    """解析规则 JSON；顶层必须是对象。`name` 只用于报错与日志。

    Raises:
        RulesError: 不是合法 JSON、含 NaN / Infinity、有重复的键，或顶层不是对象。
    """

    def reject_constant(token: str) -> Any:
        raise ValueError(f"不允许 {token}")

    def unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        keys = [key for key, _ in pairs]
        if len(keys) != len(set(keys)):
            raise ValueError(f"键重复: {sorted({k for k in keys if keys.count(k) > 1})}")
        return dict(pairs)

    try:
        data = json.loads(raw, parse_constant=reject_constant, object_pairs_hook=unique_keys)
    except ValueError as exc:
        _log.error("rules_not_json", name=name, error=str(exc))
        raise RulesError(f"规则文件 {name} 不是合法 JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise RulesError(f"规则文件 {name} 的顶层必须是对象")
    return data


def read_rules(filename: str, path: Path | None = None) -> dict[str, Any]:
    """读规则文件；`path` 为 None 时读包内 `quant/rules/<filename>`。

    Args:
        filename: 包内文件名，如 "factors_v1.json"。
        path: 外部文件；给了就只读它（`MARKET_P4_RULES_DIR` 由调用方拼成完整路径）。

    Raises:
        RulesError: 读不到或不是合法 JSON。
    """
    where = str(path) if path is not None else filename
    try:
        if path is None:
            raw = resources.files(__package__).joinpath(filename).read_bytes()
        else:
            raw = path.read_bytes()
    except OSError as exc:
        _log.error("rules_unreadable", path=where, error=str(exc))
        raise RulesError(f"读不到规则文件 {where}: {exc}") from exc
    return parse_json(raw, name=where)


def validate_model[M: BaseModel](model: type[M], data: Mapping[str, Any], *, name: str) -> M:
    """按模型校验；把 pydantic 的错误整理成一条不含输入值的 `RulesError`。"""
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        errors = [
            f"{'.'.join(str(part) for part in e['loc'])}: {e['msg']}"
            for e in exc.errors(include_input=False, include_url=False, include_context=False)
        ]
        _log.error("rules_invalid", name=name, error_count=len(errors),
                   errors=errors[:_MAX_ERRORS_SHOWN])  # fmt: skip
        shown = "; ".join(errors[:_MAX_ERRORS_SHOWN])
        raise RulesError(f"{name} 不符合模型（共 {len(errors)} 处）: {shown}") from exc


def ensure(problems: list[str], *, name: str) -> None:
    """有语义问题就记日志并抛 `RulesError`；`problems` 为空时什么都不做。"""
    if problems:
        _log.error("rules_inconsistent", name=name, problems=problems)
        raise RulesError(f"{name} 语义有误: {'; '.join(problems)}")


def canonical_json(data: Mapping[str, Any]) -> str:
    """规范 JSON：键排序、无空白、不转义中文。同样的内容（与键顺序、缩进无关）得到同样的文本。"""
    return json.dumps(
        data, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )


def config_hash(data: Mapping[str, Any]) -> str:
    """规则文件**原文字典**的规范 JSON 的 sha256 前 12 位。

    用原文而不是模型导出算：以后给模型加带默认值的键，旧文件的哈希不变。
    """
    digest = hashlib.sha256(canonical_json(data).encode("utf-8")).hexdigest()
    return digest[:CONFIG_HASH_LEN]
