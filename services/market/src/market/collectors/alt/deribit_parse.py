"""Deribit 响应解析：JSON-RPC 外壳、合约信息、期权链行、DVOL K 线。纯函数，不发请求。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

from market.collectors.alt.parsing import as_list, as_mapping, non_negative, positive
from market.domain import DvolPoint, OptionKind, OptionQuote
from netkit import ExchangeApiError, ResponseFormatError, RetryableResponseError

__all__ = [
    "ChainRows",
    "InstrumentSpec",
    "build_quotes",
    "check_throttle",
    "parse_dvol",
    "parse_index_price",
    "parse_instruments",
    "unwrap_result",
]

# 官方错误码表：10028 = too_many_requests（稍后退避重试）。
_CODE_TOO_MANY_REQUESTS: Final = 10028
_KIND_OPTION: Final = "option"
_OPTION_KINDS: Final[Mapping[str, OptionKind]] = {"call": "call", "put": "put"}
_CANDLE_FIELDS: Final = 5
_CANDLE_TS: Final = 0
_CANDLE_CLOSE: Final = 4


@dataclass(frozen=True, slots=True)
class InstrumentSpec:
    """`public/get_instruments` 里一个期权合约的静态信息。

    Attributes:
        expiry_ms: `expiration_timestamp`（交割日 08:00 UTC）。
        strike: 行权价，美元。
        kind: `option_type`。
        contract_size: 合约乘数，标的币数量 / 张（BTC、ETH 反向期权为 1）。
    """

    expiry_ms: int
    strike: float
    kind: OptionKind
    contract_size: float


@dataclass(frozen=True, slots=True)
class ChainRows:
    """`build_quotes` 的结果。

    Attributes:
        quotes: 未到期合约，按 (expiry_ms, strike, kind) 升序。
        unknown: 汇总里有、但合约信息里查不到的合约名（新挂牌，缓存需要刷新）。
        skipped: 结构不对或缺未平仓量而被丢弃的行数。
        expired: 已到期而被丢弃的行数。
    """

    quotes: tuple[OptionQuote, ...]
    unknown: frozenset[str]
    skipped: int
    expired: int


def _error_of(body: object) -> Mapping[str, Any] | None:
    if not isinstance(body, dict):
        return None
    error = body.get("error")
    return error if isinstance(error, dict) else None


def check_throttle(body: object) -> None:
    """`HttpClient.get_json` 的响应体检查：HTTP 200 但业务码是限流时要求稍后重试。"""
    error = _error_of(body)
    if error is not None and error.get("code") == _CODE_TOO_MANY_REQUESTS:
        raise RetryableResponseError(f"Deribit {_CODE_TOO_MANY_REQUESTS} too_many_requests")


def unwrap_result(body: object, path: str) -> Any:
    """取出 JSON-RPC 的 `result`。

    Raises:
        ExchangeApiError: 响应体带 `error`（HTTP 成功但业务失败）。
        ResponseFormatError: 既没有 `error` 也没有 `result`。
    """
    envelope = as_mapping(body, path)
    error = _error_of(envelope)
    if error is not None:
        code, message = error.get("code"), error.get("message")
        raise ExchangeApiError(f"{path} Deribit 错误 {code}: {message}", path=path, code=str(code))
    if "result" not in envelope:
        raise ResponseFormatError(f"{path}: 响应缺少 result")
    return envelope["result"]


def parse_instruments(result: object, symbol: str) -> Mapping[str, InstrumentSpec]:
    """合约名 → 静态信息；只收 `symbol` 的期权，结构不对的条目跳过。"""
    specs: dict[str, InstrumentSpec] = {}
    for row in as_list(result, "get_instruments.result"):
        if not isinstance(row, dict):
            continue
        name = row.get("instrument_name")
        spec = _to_spec(row, symbol)
        if isinstance(name, str) and spec is not None:
            specs[name] = spec
    return specs


def _to_spec(row: Mapping[str, Any], symbol: str) -> InstrumentSpec | None:
    if row.get("kind") != _KIND_OPTION or row.get("base_currency") != symbol:
        return None
    option_type = row.get("option_type")
    kind = _OPTION_KINDS.get(option_type) if isinstance(option_type, str) else None
    expiry_ms = row.get("expiration_timestamp")
    strike = positive(row.get("strike"))
    contract_size = positive(row.get("contract_size"))
    if kind is None or strike is None or contract_size is None:
        return None
    if isinstance(expiry_ms, bool) or not isinstance(expiry_ms, int) or expiry_ms <= 0:
        return None
    return InstrumentSpec(
        expiry_ms=expiry_ms, strike=strike, kind=kind, contract_size=contract_size
    )


def parse_index_price(rows: Sequence[object]) -> float:
    """标的指数价：汇总各行共同的 `estimated_delivery_price`，取第一个有效值。"""
    for row in rows:
        if isinstance(row, dict):
            price = positive(row.get("estimated_delivery_price"))
            if price is not None:
                return price
    raise ResponseFormatError(
        f"get_book_summary_by_currency: {len(rows)} 行里没有有效的 estimated_delivery_price"
    )


def build_quotes(
    rows: Sequence[object], specs: Mapping[str, InstrumentSpec], now_ms: int
) -> ChainRows:
    """把汇总行与合约信息拼成 `OptionQuote`。

    `open_interest` 的单位是标的币数量（官方文档：期权与正向合约为 base currency），
    张数 = `open_interest ÷ contract_size`。`mark_iv` 是年化百分数；
    `mark_iv` / `underlying_price` 缺失或不为正时填 None，不丢弃整行。
    """
    quotes: list[OptionQuote] = []
    unknown: set[str] = set()
    skipped = expired = 0
    for row in rows:
        name = row.get("instrument_name") if isinstance(row, dict) else None
        oi_base = non_negative(row.get("open_interest")) if isinstance(row, dict) else None
        if not isinstance(row, dict) or not isinstance(name, str) or oi_base is None:
            skipped += 1
            continue
        spec = specs.get(name)
        if spec is None:
            unknown.add(name)
        elif spec.expiry_ms <= now_ms:
            expired += 1
        else:
            quotes.append(_to_quote(name, row, spec, oi_base))
    ordered = sorted(quotes, key=lambda q: (q.expiry_ms, q.strike, q.kind))
    return ChainRows(tuple(ordered), frozenset(unknown), skipped, expired)


def _to_quote(
    name: str, row: Mapping[str, Any], spec: InstrumentSpec, oi_base: float
) -> OptionQuote:
    return OptionQuote(
        instrument=name,
        expiry_ms=spec.expiry_ms,
        strike=spec.strike,
        kind=spec.kind,
        oi_contracts=oi_base / spec.contract_size,
        contract_size=spec.contract_size,
        mark_iv=positive(row.get("mark_iv")),
        underlying_price=positive(row.get("underlying_price")),
    )


def parse_dvol(result: object, symbol: str) -> DvolPoint:
    """取时间最新的一根 DVOL K 线的收盘值（`[ts_ms, open, high, low, close]`，百分数）。"""
    data = as_list(as_mapping(result, "get_volatility_index_data.result").get("data"), "data")
    points = [point for point in (_to_dvol(candle, symbol) for candle in data) if point is not None]
    if not points:
        raise ResponseFormatError(
            f"get_volatility_index_data: {len(data)} 根 K 线里没有有效的 DVOL 值"
        )
    return max(points, key=lambda point: point.ts_ms)


def _to_dvol(candle: object, symbol: str) -> DvolPoint | None:
    if not isinstance(candle, list) or len(candle) < _CANDLE_FIELDS:
        return None
    ts_ms, close = candle[_CANDLE_TS], positive(candle[_CANDLE_CLOSE])
    if isinstance(ts_ms, bool) or not isinstance(ts_ms, int) or close is None:
        return None
    return DvolPoint(symbol=symbol, ts_ms=ts_ms, value=close)
