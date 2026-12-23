"""领域类型 ↔ 表行的转换（纯函数）。"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import asdict
from typing import Any, cast

from market.domain import (
    Bar1m,
    BarHtf,
    BookLevel,
    BookSnap,
    FundingSnap,
    MarketKind,
    OiSnap,
    OptionChain,
    OptionKind,
    OptionQuote,
    PriceSnap,
    StablecoinCap,
    TradeBucket,
    Venue,
)

__all__ = [
    "book_from_row",
    "book_to_row",
    "chain_from_row",
    "chain_to_row",
    "plain_rows",
]

_Plain = Bar1m | BarHtf | TradeBucket | OiSnap | FundingSnap | PriceSnap | StablecoinCap


def plain_rows(items: Sequence[_Plain]) -> list[dict[str, Any]]:
    """字段与表列一一同名的类型，直接按字段展开成行。"""
    return [asdict(item) for item in items]


def _levels_json(levels: Sequence[BookLevel]) -> str:
    return json.dumps([[level.price, level.qty_base] for level in levels])


def _levels(raw: str) -> tuple[BookLevel, ...]:
    return tuple(BookLevel(float(price), float(qty)) for price, qty in json.loads(raw))


def book_to_row(snap: BookSnap) -> dict[str, Any]:
    return {
        "venue": snap.venue,
        "market": snap.market,
        "symbol": snap.symbol,
        "ts_ms": snap.ts_ms,
        "depth_pct": snap.depth_pct,
        "covered_pct": snap.covered_pct,
        "bids_json": _levels_json(snap.bids),
        "asks_json": _levels_json(snap.asks),
    }


def book_from_row(row: Any) -> BookSnap:
    return BookSnap(
        venue=cast("Venue", row.venue),
        market=cast("MarketKind", row.market),
        symbol=row.symbol,
        ts_ms=row.ts_ms,
        bids=_levels(row.bids_json),
        asks=_levels(row.asks_json),
        depth_pct=row.depth_pct,
        covered_pct=row.covered_pct,
    )


def chain_to_row(chain: OptionChain) -> dict[str, Any]:
    quotes = [
        [
            q.instrument,
            q.expiry_ms,
            q.strike,
            q.kind,
            q.oi_contracts,
            q.contract_size,
            q.mark_iv,
            q.underlying_price,
        ]
        for q in chain.quotes
    ]
    return {
        "venue": chain.venue,
        "symbol": chain.symbol,
        "ts_ms": chain.ts_ms,
        "index_price": chain.index_price,
        "quotes_json": json.dumps(quotes),
    }


def _quote(raw: Sequence[Any]) -> OptionQuote:
    instrument, expiry_ms, strike, kind, oi_contracts, contract_size, mark_iv, underlying = raw
    return OptionQuote(
        instrument=str(instrument),
        expiry_ms=int(expiry_ms),
        strike=float(strike),
        kind=cast("OptionKind", kind),
        oi_contracts=float(oi_contracts),
        contract_size=float(contract_size),
        mark_iv=None if mark_iv is None else float(mark_iv),
        underlying_price=None if underlying is None else float(underlying),
    )


def chain_from_row(row: Any) -> OptionChain:
    quotes = tuple(_quote(item) for item in json.loads(row.quotes_json))
    return OptionChain(
        venue=cast("Venue", row.venue),
        symbol=row.symbol,
        ts_ms=row.ts_ms,
        index_price=row.index_price,
        quotes=quotes,
    )
