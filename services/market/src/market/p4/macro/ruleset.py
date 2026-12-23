"""宏观规则（`rules/macro_v2.json`）与日历兜底表（`rules/calendar_fallback.json`）的模型与加载。

阈值、口径小字、署名文案都在规则文件里，代码只负责套用。两个文件都可以由外部目录整份覆盖；
给了目录就只读目录里的文件，缺文件是配置错误，不悄悄退回包内默认。
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from datetime import datetime, time
from importlib import resources
from pathlib import Path
from typing import Annotated, Final, Self, get_args
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import AfterValidator, AwareDatetime, Field, ValidationError, model_validator

from common.logging import get_logger
from contract.macro import MAX_MACRO_EVENTS, MacroEventKind, MacroImportance
from market.p4.macro.ettime import local_to_utc_ms
from market.rules import RulesError
from market.rules.model import Pos, PosInt, RuleModel

__all__ = [
    "FALLBACK_FILE",
    "MACRO_RULES_FILE",
    "CalendarRules",
    "FallbackRow",
    "KindRule",
    "MacroV2Rules",
    "OnchainRules",
    "QqqRules",
    "UnconnectedItem",
    "load_calendar_fallback",
    "load_macro_rules",
    "parse_calendar_fallback",
    "parse_macro_rules",
]

_log = get_logger(__name__)

MACRO_RULES_FILE: Final = "macro_v2.json"
FALLBACK_FILE: Final = "calendar_fallback.json"
_RULES_SUBDIR: Final = "rules"
_MAX_ERRORS_SHOWN: Final = 5
_HOURS_PER_DAY: Final = 24
_LOCAL_TIME_PATTERN: Final = r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$"


def _check_tz(name: str) -> str:
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError(f"找不到时区 {name}（系统缺时区数据，或写错了）") from exc
    return name


Text = Annotated[str, Field(min_length=1)]
TzName = Annotated[str, AfterValidator(_check_tz)]


class OnchainRules(RuleModel):
    """链上净实现盈亏与 CDD。"""

    pnl_title: Text
    cdd_title: Text
    source: Text
    attribution: Text = Field(description="许可要求的署名，页面原样显示")
    note: Text
    fetch_days: PosInt = Field(description="每次例行拉取的完整 UTC 日数")
    publish_delay_h: Annotated[int, Field(ge=0)] = Field(
        description="一天结束后再过多久才算定稿；早于它的那一天不取"
    )
    stale_after_h: Pos
    unavailable_after_h: Pos
    sum_days: PosInt
    pctile_days: PosInt
    pctile_min_days: PosInt = Field(description="分位窗口里至少要有的天数，不足显示「积累中」")

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.unavailable_after_h <= self.stale_after_h:
            raise ValueError("unavailable_after_h 必须大于 stale_after_h")
        if self.fetch_days < self.sum_days:
            raise ValueError("fetch_days 不能小于 sum_days")
        if self.pctile_min_days > self.pctile_days:
            raise ValueError("pctile_min_days 不能大于 pctile_days")
        return self


class QqqRules(RuleModel):
    """纳指代理（QQQUSDT 永续）。"""

    title: Text
    note: Text = Field(description="口径小字，`{venue}` 换成实际取到数据的场所名")
    bars_1h: PosInt
    bars_1d: PosInt
    max_age_h: Pos = Field(description="最近一根 1h 条收盘超过它就不可用")
    change_days: PosInt

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if "{venue}" not in self.note:
            raise ValueError("note 必须含 {venue} 占位符")
        if self.bars_1h <= self.change_days * _HOURS_PER_DAY:
            raise ValueError("bars_1h 必须大于 change_days 对应的小时数")
        return self


class KindRule(RuleModel):
    """一类宏观事件的展示名、重要度与发布机构。"""

    kind: MacroEventKind
    title: Text
    label: Text = Field(description="小字里用的简称")
    importance: MacroImportance
    agency: Text


class CalendarRules(RuleModel):
    """经济日历。"""

    title: Text
    attribution: Text = Field(description="署名，`{agencies}` 换成所列事件的发布机构")
    horizon_days: PosInt
    max_events: Annotated[int, Field(ge=1, le=MAX_MACRO_EVENTS)]
    verified_max_age_h: Pos = Field(description="在线日程多久没更新就改用兜底表并标「未校验」")
    tz: TzName
    fomc_statement_local: str = Field(
        pattern=r"^\d{2}:\d{2}$", description="声明时刻缺失时按会议最后一天的这个当地时刻"
    )
    kinds: tuple[KindRule, ...]

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if "{agencies}" not in self.attribution:
            raise ValueError("attribution 必须含 {agencies} 占位符")
        counts = Counter(rule.kind for rule in self.kinds)
        if set(counts) != set(get_args(MacroEventKind)) or max(counts.values()) > 1:
            raise ValueError("kinds 必须恰好覆盖每一类事件各一次")
        time.fromisoformat(self.fomc_statement_local)
        return self

    @property
    def zone(self) -> ZoneInfo:
        return ZoneInfo(self.tz)

    @property
    def fomc_statement_time(self) -> time:
        return time.fromisoformat(self.fomc_statement_local)

    def rule_for(self, kind: MacroEventKind) -> KindRule:
        return next(rule for rule in self.kinds if rule.kind == kind)


class UnconnectedItem(RuleModel):
    """保留在列表里、但因许可原因不接的条目。"""

    id: Text
    title: Text
    reason: Text


class MacroV2Rules(RuleModel):
    """P4 宏观规则。"""

    rule_version: Text
    onchain: OnchainRules
    qqq: QqqRules
    calendar: CalendarRules
    unconnected: tuple[UnconnectedItem, ...]

    @model_validator(mode="after")
    def _unique(self) -> Self:
        ids = [item.id for item in self.unconnected]
        if len(ids) != len(set(ids)):
            raise ValueError(f"unconnected 的 id 重复: {ids}")
        return self


class FallbackRow(RuleModel):
    """兜底表的一行：一个已知日程，以及它是何时对照官方原文核对的。"""

    kind: MacroEventKind
    title: Text
    local_time: str = Field(pattern=_LOCAL_TIME_PATTERN, description="当地时间，不带时区")
    tz: TzName
    source_url: str = Field(pattern=r"^https://", description="官方日程页")
    verified_at: AwareDatetime | None = Field(
        description="对照官方原文核对的时刻，必须带时区；还没核对过为 null"
    )
    tentative: bool = Field(default=False, description="官方注明「确认前为暂定」的日期")

    @model_validator(mode="after")
    def _real_moment(self) -> Self:
        local_to_utc_ms(datetime.fromisoformat(self.local_time), ZoneInfo(self.tz))
        return self

    @property
    def ts_ms(self) -> int:
        return local_to_utc_ms(datetime.fromisoformat(self.local_time), ZoneInfo(self.tz))


class _FallbackFile(RuleModel):
    note: Text
    events: tuple[FallbackRow, ...]

    @model_validator(mode="after")
    def _unique(self) -> Self:
        counts = Counter((row.kind, row.local_time[:10]) for row in self.events)
        repeated = sorted(f"{kind} {day}" for (kind, day), n in counts.items() if n > 1)
        if repeated:
            raise ValueError(f"同一天的同类事件重复: {repeated}")
        return self


def _invalid(name: str, exc: ValidationError) -> RulesError:
    errors = [
        f"{'.'.join(str(part) for part in e['loc'])}: {e['msg']}"
        for e in exc.errors(include_input=False, include_url=False, include_context=False)
    ]
    _log.error("macro_rules_invalid", file=name, error_count=len(errors),
               errors=errors[:_MAX_ERRORS_SHOWN])  # fmt: skip
    return RulesError(f"{name} 有误: {'; '.join(errors[:_MAX_ERRORS_SHOWN])}")


def parse_macro_rules(raw: str | bytes) -> MacroV2Rules:
    """解析并校验 `macro_v2.json`；有误抛 `RulesError`。"""
    try:
        return MacroV2Rules.model_validate_json(raw)
    except ValidationError as exc:
        raise _invalid(MACRO_RULES_FILE, exc) from exc


def parse_calendar_fallback(raw: str | bytes) -> tuple[FallbackRow, ...]:
    """解析并校验 `calendar_fallback.json`；有误抛 `RulesError`。"""
    try:
        return _FallbackFile.model_validate_json(raw).events
    except ValidationError as exc:
        raise _invalid(FALLBACK_FILE, exc) from exc


def _read(name: str, rules_dir: Path | None) -> bytes:
    path = None if rules_dir is None else rules_dir / name
    try:
        if path is not None:
            return path.read_bytes()
        return resources.files(__package__).joinpath(_RULES_SUBDIR, name).read_bytes()
    except OSError as exc:
        _log.error("macro_rules_unreadable", path=str(path or name), error=str(exc))
        raise RulesError(f"读不到规则文件 {path or name}: {exc}") from exc


def load_macro_rules(rules_dir: Path | None = None) -> MacroV2Rules:
    """读宏观规则；`rules_dir` 为 None 用包内文件。

    Raises:
        RulesError: 读不到或内容有误。
    """
    rules = parse_macro_rules(_read(MACRO_RULES_FILE, rules_dir))
    _log.info("macro_rules_loaded", rule_version=rules.rule_version, external=rules_dir is not None)
    return rules


def load_calendar_fallback(rules_dir: Path | None = None) -> tuple[FallbackRow, ...]:
    """读日历兜底表；`rules_dir` 为 None 用包内文件。

    Raises:
        RulesError: 读不到或内容有误。
    """
    rows = parse_calendar_fallback(_read(FALLBACK_FILE, rules_dir))
    _log.info("calendar_fallback_loaded", external=rules_dir is not None,
              rows=_by_kind(row.kind for row in rows))  # fmt: skip
    return rows


def _by_kind(kinds: Iterable[str]) -> dict[str, int]:
    return dict(sorted(Counter(kinds).items()))
