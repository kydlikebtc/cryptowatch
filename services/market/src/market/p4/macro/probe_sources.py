"""公布值探测用的两个公开接口：地址、序列号、解析。都不需要密钥，请求里也不带任何身份信息。

- `bls`：劳工统计局公共接口第一版（不注册即可用）。按来源地址限量，公开说明是每天约 25 次请求，
  所以这里每次运行最多问 24 次；对方回「超过当日限额」或 403 / 429 就停，不重试。
- `fred`：圣路易斯联储把同一序列转成 CSV 的公开下载地址。它是转发，自己有缓存、出得更晚，只作旁证。

两边都返回一串「月份 → 值」。值按原文保留（字符串），这里只关心某个月份**有没有出现**。
"""

from __future__ import annotations

import csv
import io
import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Final, Literal

from market.collectors.alt.parsing import as_list, as_mapping
from netkit import ResponseFormatError

__all__ = [
    "SOURCES",
    "ProbeError",
    "ProbeKind",
    "ProbeSource",
    "QuotaError",
    "Readings",
    "parse_bls",
    "parse_fred",
]

ProbeKind = Literal["nfp", "cpi", "ppi"]
Readings = Mapping[str, str]
"""月份（"2026-12"）→ 原文里的值。"""

_BLS_OK: Final = "REQUEST_SUCCEEDED"
_BLS_QUOTA_WORDS: Final = "threshold"
_BLS_MONTH: Final = re.compile(r"M(0[1-9]|1[0-2])")
_BLS_MISSING: Final = "-"
"""没有数据的月份照样有一行，值写成「-」（2025 年 10 月因政府停摆就是这样）。"""
_FRED_ROW_LEN: Final = 2
_FRED_DATE: Final = re.compile(r"(\d{4}-\d{2})-\d{2}")
_FRED_MISSING: Final = "."


class ProbeError(Exception):
    """这一次没有读到可用的结果；下一次照常再试。"""


class QuotaError(ProbeError):
    """对方明确拒绝（超过限额）：这个来源不再问了。"""


def parse_bls(payload: object) -> Readings:
    """劳工统计局的 JSON → 各月的值；全年平均（M13）与没有值的月份不算。

    Raises:
        QuotaError: 对方说超过了当日限额。
        ProbeError: 请求没有被受理，或结构与预期不符。
    """
    try:
        body = as_mapping(payload, "bls")
        if body.get("status") != _BLS_OK:
            message = "; ".join(str(item) for item in as_list(body.get("message"), "bls.message"))
            if _BLS_QUOTA_WORDS in message.casefold():
                raise QuotaError(message)
            raise ProbeError(message or f"状态 {body.get('status')!r}")
        series = as_list(as_mapping(body.get("Results"), "bls.Results").get("series"), "bls.series")
        rows = as_list(as_mapping(series[0], "bls.series[0]").get("data"), "bls.data")
        found = dict(_bls_row(as_mapping(row, "bls.row")) for row in rows)
    except (ResponseFormatError, IndexError) as exc:
        raise ProbeError(f"响应结构与预期不符: {exc}") from exc
    found.pop("", None)
    if not found:
        raise ProbeError("响应里没有任何月份")
    return found


def _bls_row(row: Mapping[str, Any]) -> tuple[str, str]:
    """（月份, 值）；不是月度行、或那个月没有值时月份为空串。"""
    month, value = _BLS_MONTH.fullmatch(str(row.get("period"))), row.get("value")
    if month is None or value in (None, "", _BLS_MISSING):
        return "", ""
    return f"{row.get('year')}-{month[1]}", str(value)


def parse_fred(text: str) -> Readings:
    """CSV（`observation_date,<序列号>`）→ 各月的值；「.」表示那个月还没有值。

    Raises:
        ProbeError: 一行数据都认不出来（多半是错误页）。
    """
    found: dict[str, str] = {}
    for row in csv.reader(io.StringIO(text)):
        month = _FRED_DATE.fullmatch(row[0]) if len(row) == _FRED_ROW_LEN else None
        if month is not None and row[1] not in ("", _FRED_MISSING):
            found[month[1]] = row[1]
    if not found:
        raise ProbeError("CSV 里没有任何月份")
    return found


def _bls_text(text: str) -> Readings:
    try:
        return parse_bls(json.loads(text))
    except json.JSONDecodeError as exc:
        raise ProbeError("响应不是 JSON") from exc


@dataclass(frozen=True, slots=True)
class ProbeSource:
    """一个公开接口。

    Attributes:
        series: 每类数据对应的序列号（季调后的总体值；它们与新闻稿同时更新）。
        max_requests: 一次运行最多问几次。
    """

    name: str
    base_url: str
    series: Mapping[ProbeKind, str]
    max_requests: int
    parse: Callable[[str], Readings]

    def url(self, kind: ProbeKind) -> str:
        return f"{self.base_url}{self.series[kind]}"


SOURCES: Final[Mapping[str, ProbeSource]] = {
    "bls": ProbeSource(
        name="bls",
        base_url="https://api.bls.gov/publicAPI/v1/timeseries/data/",
        series={"nfp": "CES0000000001", "cpi": "CUSR0000SA0", "ppi": "WPSFD4"},
        max_requests=24,
        parse=_bls_text,
    ),
    "fred": ProbeSource(
        name="fred",
        base_url="https://fred.stlouisfed.org/graph/fredgraph.csv?id=",
        series={"nfp": "PAYEMS", "cpi": "CPIAUCSL", "ppi": "PPIFIS"},
        max_requests=120,
        parse=parse_fred,
    ),
}
