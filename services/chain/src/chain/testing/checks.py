"""验收断言：对外的块、梯度条目、哨兵文案里不许出现完整钱包地址（规格 2.6）。"""

from __future__ import annotations

from pydantic import BaseModel

from contract import FULL_ADDRESS_PATTERN

__all__ = ["assert_no_full_address", "full_addresses_in"]


def full_addresses_in(payload: BaseModel | str) -> tuple[str, ...]:
    """块（或序列化后的文本）里出现的完整地址，去重、升序；没有为空。"""
    text = payload if isinstance(payload, str) else payload.model_dump_json()
    return tuple(sorted(set(FULL_ADDRESS_PATTERN.findall(text))))


def assert_no_full_address(payload: BaseModel | str) -> None:
    """有完整地址就失败；报错信息里只给个数，不带地址原文。"""
    found = full_addresses_in(payload)
    if found:
        raise AssertionError(f"对外内容里出现了 {len(found)} 个完整地址")
