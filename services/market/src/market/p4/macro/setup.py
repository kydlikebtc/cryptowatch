"""宏观接线共用的一份配置：两份规则、日历兜底表、启用了哪些来源。启动时读一次。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

from market.config import Settings
from market.p4.macro.calendar import CalendarEntry, fallback_entries
from market.p4.macro.ruleset import MacroV2Rules, load_calendar_fallback, load_macro_rules
from market.p4.macro.sources import MacroOptions
from market.p4.macro.wiring_rules import MacroWiringRules, load_wiring_rules

__all__ = ["BITVIEW", "CALENDARS", "QQQ_SOURCE", "MacroSetup", "load_setup"]

QQQ_SOURCE: Final = "qqq"
BITVIEW: Final = "bitview"
CALENDARS: Final = ("bea", "fed", "bls")


@dataclass(frozen=True, slots=True)
class MacroSetup:
    """启动后不再变。"""

    rules: MacroV2Rules
    wiring: MacroWiringRules
    fallback: tuple[CalendarEntry, ...]
    options: MacroOptions

    def enabled(self, name: str) -> bool:
        """该来源是否在 `MARKET_MACRO_SOURCES` 里。"""
        return name in self.options.sources

    @property
    def calendars(self) -> tuple[str, ...]:
        """启用的日程来源。"""
        return tuple(name for name in CALENDARS if self.enabled(name))


def load_setup(settings: Settings) -> MacroSetup:
    """读规则与环境配置。

    Raises:
        market.rules.RulesError | quant.rules.RulesError: 规则文件读不到或内容有误。
    """
    rules_dir = settings.p4_rules_dir
    return MacroSetup(
        rules=load_macro_rules(rules_dir),
        wiring=load_wiring_rules(rules_dir),
        fallback=fallback_entries(load_calendar_fallback(rules_dir)),
        options=MacroOptions.from_settings(settings),
    )
