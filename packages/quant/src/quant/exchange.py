"""服务之间文件交换格式 `p4-exchange-1` 的编解码（P4 规格 4.2）。

一个导出目录 = `manifest.json` + 每条序列一个 JSON Lines 文件。两边（research / market）共用本模块，
自己不各写一套。只做「字符串 ↔ 类型」，不碰文件系统：读写文件由调用方负责。

文件是两个服务之间的信任边界，解码从严：重复键、多键缺键、布尔值冒充数字、`NaN` / 无穷大都抛
`ExchangeError`。浮点数用 JSON 的最短可还原写法，往返逐位相等。

以下几样是实现时补的，不在 `__all__`（签名锁不含它们，等集成方确认后再纳入）：

- `MetricLine` 与编解码：规格 4.2 只给了点行，没有给出 `p2_metrics.jsonl` 把多条点序列放在一个文件里
  时怎么带序列名，这里补成「序列名 + 点行」；
- `ReplaySummary` / `PanelFileMeta` 与读写：长回放产物与面板文件的版本、行数与校验和。
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, fields
from typing import Annotated, Any, Final, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from quant import _exchange_json as strict
from quant._exchange_files import EVENTS_FILE as EVENTS_FILE
from quant._exchange_files import MANIFEST_FILE as MANIFEST_FILE
from quant._exchange_files import METRICS_FILE as METRICS_FILE
from quant._exchange_files import PIVOTS_FILE as PIVOTS_FILE
from quant._exchange_files import SUMMARY_FILE as SUMMARY_FILE
from quant._exchange_files import PanelFileMeta as PanelFileMeta
from quant._exchange_files import ProductFile as ProductFile
from quant._exchange_files import ReplaySummary as ReplaySummary
from quant._exchange_files import RuleGap as RuleGap
from quant._exchange_files import dev_end_problem as dev_end_problem
from quant._exchange_files import panel_meta_name as panel_meta_name
from quant.factors.spec import FactorValue, Origin, Reason
from quant.outcomes import OutcomeEvent, OutcomeSource
from quant.rules import canonical_json
from quant.series import TF_MS, Bar, Point, Tf

__all__ = [
    "EXCHANGE_FORMAT",
    "ExchangeError",
    "Manifest",
    "PanelLine",
    "PivotLine",
    "SeriesFile",
    "data_hash",
    "decode_bar",
    "decode_event",
    "decode_panel_line",
    "decode_pivot",
    "decode_point",
    "dump_manifest",
    "encode_bar",
    "encode_event",
    "encode_panel_line",
    "encode_pivot",
    "encode_point",
    "lines_checksum",
    "parse_manifest",
]

EXCHANGE_FORMAT: Final = "p4-exchange-1"
_BAR_CELLS: Final = 8
_POINT_CELLS: Final = 4


class ExchangeError(Exception):
    """文件内容不符合交换格式（报错里带行号由调用方补）。"""


class SeriesFile(BaseModel):
    """清单里的一个序列文件。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["bars", "points"]
    file: str = Field(pattern=r"^[A-Za-z0-9._-]+\.jsonl$", description="相对导出目录的文件名")
    venue: str | None = Field(description="K 线的场所；点序列为 null")
    market: str | None = Field(description="K 线的市场；点序列为 null")
    tf: Tf | None = Field(description="K 线的周期；点序列为 null")
    metric: str | None = Field(description="点序列名；K 线为 null")
    rows: Annotated[int, Field(ge=0)]
    first_ms: Annotated[int, Field(ge=0)] | None = Field(
        description="首行的 open_ms / ts_ms；空为 null"
    )
    last_ms: Annotated[int, Field(ge=0)] | None = Field(description="末行的；空为 null")
    checksum: str = Field(min_length=1, description="见 lines_checksum")

    @model_validator(mode="after")
    def _addressed(self) -> Self:
        bar_parts = (self.venue, self.market, self.tf)
        if self.kind == "bars" and (None in bar_parts or self.metric is not None):
            raise ValueError("bars 必须有 venue / market / tf，且没有 metric")
        if self.kind == "points" and (any(bar_parts) or self.metric is None):
            raise ValueError("points 只有 metric")
        if (self.rows == 0) != (self.first_ms is None) or (self.rows == 0) != (
            self.last_ms is None
        ):
            raise ValueError("rows 为 0 时 first_ms / last_ms 必须为 null，否则必须有值")
        return self


class Manifest(BaseModel):
    """导出目录的 `manifest.json`。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    format: Literal["p4-exchange-1"]
    symbol: str = Field(min_length=1)
    from_ms: Annotated[int, Field(ge=0)] = Field(description="导出区间起点（按可得时刻，不含）")
    to_ms: Annotated[int, Field(ge=0)] = Field(description="导出区间终点（含）")
    data_hash: str = Field(min_length=1, description="见 data_hash()")
    created_ms: Annotated[int, Field(ge=0)]
    series: tuple[SeriesFile, ...]
    dev_end_ms: Annotated[int, Field(ge=0)] | None = Field(
        None, description="研究登记的开发区终点；早先导出的清单没有，为 null"
    )
    past_dev_end: bool | None = Field(
        None, description="to_ms 是否晚于开发区终点（混进了留出集）；与 dev_end_ms 同时有无"
    )

    @model_validator(mode="after")
    def _marked(self) -> Self:
        problem = dev_end_problem(self.dev_end_ms, self.past_dev_end, self.to_ms)
        if problem is not None:
            raise ValueError(problem)
        return self


@dataclass(frozen=True, slots=True)
class PanelLine:
    """面板导出文件的一行：一个因子取值，加上它所属的标的、因子集版本与来源。"""

    symbol: str
    factor_set_version: str
    origin: Origin
    value: FactorValue


@dataclass(frozen=True, slots=True)
class PivotLine:
    """`pivots.jsonl` 的一行：一枚已确认拐点。

    Attributes:
        level: "small"（4H）/ "mid"（1D）/ "large"（1W）。
        kind: "high" / "low"。
        price: 极值价，美元。
        extreme_ms: 极值所在 K 线的开盘时刻。
        confirmed_ms: 触发确认的那根 K 线的收盘时刻（可得时刻）。
    """

    level: Literal["small", "mid", "large"]
    kind: Literal["high", "low"]
    price: float
    extreme_ms: int
    confirmed_ms: int


@dataclass(frozen=True, slots=True)
class MetricLine:
    """`p2_metrics.jsonl` 的一行：某条 `p2.*` 点序列上的一个点。"""

    metric: str
    point: Point


_VALUE_FIELDS: Final[strict.Parsers] = {
    "factor_id": strict.text, "version": strict.integer, "ts_ms": strict.millis,
    "official": strict.flag, "raw": strict.optional(strict.finite),
    "cat": strict.optional(strict.text), "norm": strict.optional(strict.finite),
    "coverage": strict.optional(strict.finite), "baseline_n": strict.integer,
    "seed_share": strict.finite, "reason": strict.optional(strict.one_of(Reason)),
    "as_of_ms": strict.optional(strict.millis),
}  # fmt: skip
_PANEL_FIELDS: Final[strict.Parsers] = {
    "symbol": strict.text, "factor_set_version": strict.text, "origin": strict.one_of(Origin),
    **_VALUE_FIELDS,
}  # fmt: skip
_EVENT_FIELDS: Final[strict.Parsers] = {
    "event_id": strict.text, "rule_id": strict.text, "rule_version": strict.text,
    "cat": strict.text, "dir": strict.direction, "severity": strict.text, "ts_ms": strict.millis,
    "price": strict.optional(strict.finite), "source": strict.one_of(OutcomeSource),
}  # fmt: skip
_PIVOT_FIELDS: Final[strict.Parsers] = {
    "level": strict.one_of(Literal["small", "mid", "large"]),
    "kind": strict.one_of(Literal["high", "low"]),
    "price": strict.finite, "extreme_ms": strict.millis, "confirmed_ms": strict.millis,
}  # fmt: skip


@contextmanager
def _format_errors() -> Iterator[None]:
    """零件与数据类自己的 `ValueError` 统一转成 `ExchangeError`。"""
    try:
        yield
    except ValueError as exc:
        raise ExchangeError(str(exc)) from exc


def _dump(payload: object) -> str:
    with _format_errors():
        return strict.dump(payload)


def _shallow(item: Any) -> dict[str, Any]:
    return {field.name: getattr(item, field.name) for field in fields(item)}


def encode_bar(bar: Bar) -> str:
    """K 线 → 一行 `[open_ms, open, high, low, close, vol_base, buy_base, sell_base]`，不含换行。"""
    return _dump(
        [
            bar.open_ms, bar.open, bar.high, bar.low, bar.close,
            bar.vol_base, bar.buy_base, bar.sell_base,
        ]
    )  # fmt: skip


def decode_bar(line: str, tf: Tf) -> Bar:
    """`encode_bar` 的逆：`close_ms` 由周期推出，`coverage` 视为 1.0（交易所历史 K 线无缺口）。

    Raises:
        ExchangeError: 不是合法 JSON 数组、长度或类型不对。
    """
    taker = strict.optional(strict.finite)
    with _format_errors():
        cells = strict.cells(line, _BAR_CELLS)
        open_ms = strict.millis(cells[0])
        first, high, low, last, vol = (strict.finite(cell) for cell in cells[1:6])
        return Bar(
            open_ms, open_ms + TF_MS[tf], first, high, low, last, vol,
            taker(cells[6]), taker(cells[7]), 1.0,
        )  # fmt: skip


def _point(cells: Sequence[Any]) -> Point:
    ts_ms, avail_ms, value, text = cells
    return Point(
        strict.millis(ts_ms), strict.millis(avail_ms),
        strict.optional(strict.finite)(value), strict.optional(strict.text)(text),
    )  # fmt: skip


def encode_point(point: Point) -> str:
    """点 → 一行 `[ts_ms, avail_ms, value, text]`。"""
    return _dump([point.ts_ms, point.avail_ms, point.value, point.text])


def decode_point(line: str) -> Point:
    """`encode_point` 的逆。

    Raises:
        ExchangeError: 格式不对，或 `value` 与 `text` 都为空。
    """
    with _format_errors():
        return _point(strict.cells(line, _POINT_CELLS))


def encode_metric(line: MetricLine) -> str:
    """`p2.*` 点 → 一行 `[metric, ts_ms, avail_ms, value, text]`。"""
    point = line.point
    return _dump([line.metric, point.ts_ms, point.avail_ms, point.value, point.text])


def decode_metric(line: str) -> MetricLine:
    """`encode_metric` 的逆。

    Raises:
        ExchangeError: 格式不对。
    """
    with _format_errors():
        metric, *cells = strict.cells(line, _POINT_CELLS + 1)
        return MetricLine(strict.text(metric), _point(cells))


def encode_panel_line(line: PanelLine) -> str:
    """面板行 → 一行 JSON 对象。

    键名同 `FactorValue` 字段，加 `symbol` / `factor_set_version` / `origin`。
    """
    head = {
        "symbol": line.symbol, "factor_set_version": line.factor_set_version, "origin": line.origin,
    }  # fmt: skip
    return _dump({**head, **_shallow(line.value)})


def decode_panel_line(line: str) -> PanelLine:
    """`encode_panel_line` 的逆。

    Raises:
        ExchangeError: 缺键、多键或类型不对。
    """
    with _format_errors():
        cells = strict.record(line, _PANEL_FIELDS)
        value = FactorValue(**{key: cells[key] for key in _VALUE_FIELDS})
    return PanelLine(cells["symbol"], cells["factor_set_version"], cells["origin"], value)


def encode_event(event: OutcomeEvent) -> str:
    """哨兵事件 → 一行 JSON 对象，键名同 `OutcomeEvent` 字段；长回放写出的 `source` 恒为 replay。"""
    return _dump(_shallow(event))


def decode_event(line: str) -> OutcomeEvent:
    """`encode_event` 的逆。

    Raises:
        ExchangeError: 缺键、多键或类型不对。
    """
    with _format_errors():
        return OutcomeEvent(**strict.record(line, _EVENT_FIELDS))


def encode_pivot(pivot: PivotLine) -> str:
    """已确认拐点 → 一行 JSON 对象。"""
    return _dump(_shallow(pivot))


def decode_pivot(line: str) -> PivotLine:
    """`encode_pivot` 的逆。

    Raises:
        ExchangeError: 缺键、多键或类型不对，价格不为正，或确认时刻不晚于极值时刻。
    """
    with _format_errors():
        pivot = PivotLine(**strict.record(line, _PIVOT_FIELDS))
    if pivot.price <= 0 or pivot.confirmed_ms <= pivot.extreme_ms:
        raise ExchangeError(f"拐点的价格或时刻不合理: {pivot}")
    return pivot


def lines_checksum(lines: Iterable[str]) -> str:
    """一个序列文件的校验和：逐行（不含换行符）以 `\\n` 连接后的 sha256 十六进制。流式计算。"""
    digest = hashlib.sha256()
    for index, line in enumerate(lines):
        digest.update(f"\n{line}".encode() if index else line.encode())
    return digest.hexdigest()


def data_hash(files: Sequence[SeriesFile]) -> str:
    """整份数据的指纹：各序列（标识、行数、首末时刻、校验和）排序后的规范 JSON 的 sha256。

    与导出顺序、文件名无关；用来证明两次运行用的是同一份数据。
    """
    rows = sorted(canonical_json(file.model_dump(exclude={"file"})) for file in files)
    return hashlib.sha256("\n".join(rows).encode()).hexdigest()


def _parse_model[M: BaseModel](model: type[M], text: str, name: str) -> M:
    try:
        return model.model_validate_json(text, strict=True)
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(part) for part in first["loc"]) or "全文"
        raise ExchangeError(
            f"{name}不符合 {EXCHANGE_FORMAT}（{exc.error_count()} 处）: {where}: {first['msg']}"
        ) from exc


def dump_manifest(manifest: Manifest) -> str:
    """清单 → 带缩进的 JSON 文本，末尾有换行。"""
    return manifest.model_dump_json(indent=2) + "\n"


def _check_unique(series: Sequence[SeriesFile]) -> None:
    keys = [(f.kind, f.venue, f.market, f.tf, f.metric) for f in series]
    names = [f.file for f in series]
    if len(set(keys)) != len(keys) or len(set(names)) != len(names):
        raise ExchangeError("清单里有重复的序列或文件名")


def parse_manifest(text: str) -> Manifest:
    """解析清单。

    Raises:
        ExchangeError: 不是合法 JSON、`format` 不是 `p4-exchange-1`、字段不符，`data_hash`
            与 `series` 对不上，或有重复的序列 / 文件名。
    """
    manifest = _parse_model(Manifest, text, "清单")
    _check_unique(manifest.series)
    actual = data_hash(manifest.series)
    if actual != manifest.data_hash:
        raise ExchangeError(f"data_hash 对不上: 清单写 {manifest.data_hash}，按序列算得 {actual}")
    return manifest


def dump_note(note: ReplaySummary | PanelFileMeta) -> str:
    """长回放汇总 / 面板旁挂说明 → 带缩进的 JSON 文本，末尾有换行。"""
    return note.model_dump_json(indent=2) + "\n"


def parse_summary(text: str) -> ReplaySummary:
    """解析长回放汇总。

    Raises:
        ExchangeError: 不是合法 JSON、版本或字段不符。
    """
    return _parse_model(ReplaySummary, text, "长回放汇总")


def parse_panel_meta(text: str) -> PanelFileMeta:
    """解析面板旁挂说明。

    Raises:
        ExchangeError: 不是合法 JSON、版本或字段不符。
    """
    return _parse_model(PanelFileMeta, text, "面板说明")
