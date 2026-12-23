"""OKX V5 公开接口的外壳：GET、拆 `{code, msg, data}`、业务限流重试，以及合约面值。"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from types import MappingProxyType
from typing import Any, Final

from chain.collectors.cex.parsing import as_list, as_mapping, need_positive
from common.logging import get_logger
from netkit import (
    ExchangeApiError,
    HttpClient,
    Params,
    ResponseFormatError,
    RetryableResponseError,
)

__all__ = [
    "GROUP_PUBLIC",
    "GROUP_RUBIK",
    "OKX_URL",
    "ContractSizes",
    "FaceLoader",
    "OkxApi",
    "swap_id",
]

OKX_URL: Final = "https://www.okx.com"
GROUP_RUBIK: Final = "rubik"
GROUP_PUBLIC: Final = "public"
_P_INSTRUMENTS: Final = "/api/v5/public/instruments"
_CODE_OK: Final = "0"
_CODE_RATE_LIMITED: Final = "50011"
_log = get_logger(__name__)

FaceLoader = Callable[[str], Awaitable[float]]
"""按标的返回一张合约对应的标的币数量；失败抛 `CollectorError`。"""


def swap_id(symbol: str, quote: str) -> str:
    """永续合约名，如 "BTC-USDT-SWAP"。"""
    return f"{symbol}-{quote}-SWAP"


class OkxApi:
    """带统一外壳解析的 GET。"""

    def __init__(self, http: HttpClient, base_url: str) -> None:
        self._http = http
        self._base_url = base_url.rstrip("/")

    async def rows(self, path: str, params: Params, *, group: str) -> list[Any]:
        """返回 `data` 数组；业务错误抛 `ExchangeApiError`，50011（限流）按退避重试。"""
        raw = await self._http.get_json(
            f"{self._base_url}{path}", params, group=group, check=_check_retryable
        )
        body = as_mapping(raw, path)
        code = str(body.get("code"))
        if code != _CODE_OK:
            message = f"{path} 业务错误 {code}: {body.get('msg')!s:.120}"
            raise ExchangeApiError(message, path=path, code=code)
        return as_list(body.get("data"), path)


class ContractSizes:
    """合约面值（`GET /api/v5/public/instruments`，20 次 / 2 秒）：正向合约的 `ctVal × ctMult`。

    面值是合约规格，查到后缓存；`refresh` 强制重查（WS 每次建连前用）。
    """

    def __init__(self, api: OkxApi, quote: str) -> None:
        self._api = api
        self._quote = quote
        self._cache: Mapping[str, float] = MappingProxyType({})

    async def face_base(self, symbol: str) -> float:
        """一张合约对应的标的币数量（BTC-USDT-SWAP 为 0.01 BTC）。"""
        cached = self._cache.get(symbol)
        return cached if cached is not None else await self.refresh(symbol)

    async def refresh(self, symbol: str) -> float:
        """重查并更新缓存。"""
        inst_id = swap_id(symbol, self._quote)
        rows = await self._api.rows(
            _P_INSTRUMENTS, {"instType": "SWAP", "instId": inst_id}, group=GROUP_PUBLIC
        )
        if len(rows) != 1:
            raise ResponseFormatError(f"{_P_INSTRUMENTS}: 没有返回唯一的 {inst_id}")
        face = _parse_face(as_mapping(rows[0], _P_INSTRUMENTS), inst_id, symbol)
        self._cache = MappingProxyType({**self._cache, symbol: face})
        _log.info("okx_contract_size", inst_id=inst_id, base_per_contract=face)
        return face


def _parse_face(row: Mapping[str, Any], inst_id: str, symbol: str) -> float:
    if (
        row.get("instId") != inst_id
        or row.get("ctType") != "linear"
        or row.get("ctValCcy") != symbol
    ):
        raise ResponseFormatError(
            f"{inst_id} 不是以 {symbol} 计面值的正向合约: "
            f"ctType={row.get('ctType')!r} ctValCcy={row.get('ctValCcy')!r}"
        )
    return need_positive(row.get("ctVal"), inst_id) * need_positive(row.get("ctMult"), inst_id)


def _check_retryable(body: Any) -> None:
    if isinstance(body, dict) and str(body.get("code")) == _CODE_RATE_LIMITED:
        raise RetryableResponseError(f"业务限流 {_CODE_RATE_LIMITED}")
