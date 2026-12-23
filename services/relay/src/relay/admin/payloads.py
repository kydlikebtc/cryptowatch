"""请求体与查询参数的校验。错误码形如 `invalid_days`，前端据此标出是哪一项。"""

from __future__ import annotations

from typing import Annotated, Final

from fastapi import Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from common.logging import get_logger
from relay.admin.limits import DEFAULT_LIMITS
from relay.admin_ops import MAX_BATCH
from relay.httpkit import ApiError

__all__ = ["CreateCodesBody", "ExtendBody", "LoginBody", "parse_body", "query_int"]

_log = get_logger(__name__)

MAX_ID: Final = 2**63 - 1  # SQLite 整数列的上限，再大就绑定不进去
_MAX_INT_DIGITS: Final = 19

Days = Annotated[int, Field(ge=1, le=DEFAULT_LIMITS.max_days)]


class _Body(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True, str_strip_whitespace=True)


class LoginBody(_Body):
    token: str


class CreateCodesBody(_Body):
    label: str = Field(min_length=1, max_length=DEFAULT_LIMITS.max_label_chars)
    days: Days
    devices: int = Field(default=1, ge=1, le=DEFAULT_LIMITS.max_devices)
    count: int = Field(default=1, ge=1, le=MAX_BATCH)
    note: str | None = Field(default=None, max_length=DEFAULT_LIMITS.max_note_chars)

    @field_validator("note", mode="after")
    @classmethod
    def _blank_note_is_none(cls, value: str | None) -> str | None:
        return value or None


class ExtendBody(_Body):
    days: Days


def parse_body[B: BaseModel](model: type[B], body: bytes) -> B:
    """
    Raises:
        ApiError: 422 `invalid_<字段>`；不是合法 JSON、多了未知字段时是 `invalid_body`。
    """
    try:
        return model.model_validate_json(body)
    except ValidationError as exc:
        # 只取字段名：错误详情里会带着用户输入，不能进日志。
        locations = [error["loc"] for error in exc.errors(include_input=False, include_url=False)]
        fields = [str(loc[0]) for loc in locations if loc and loc[0] in model.model_fields]
        _log.warning("admin_body_invalid", model=model.__name__, fields=fields)
        raise ApiError(422, f"invalid_{fields[0] if fields else 'body'}") from exc


def query_int(request: Request, name: str, *, default: int | None, maximum: int) -> int | None:
    """读一个正整数查询参数；没带（或为空）用 `default`。

    Raises:
        ApiError: 400 `invalid_<参数名>`。
    """
    raw = request.query_params.get(name, "")
    if raw == "":
        return default
    if raw.isascii() and raw.isdigit() and len(raw) <= _MAX_INT_DIGITS:
        value = int(raw)
        if 1 <= value <= maximum:
            return value
    raise ApiError(400, f"invalid_{name}")
