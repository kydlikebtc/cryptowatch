"""P2 规则文件的加载与校验：`structure_v1.json`（结构引擎）与 `sentinels_v1.json`（哨兵与推送）。

缺省读包内文件；`MARKET_STRUCTURE_RULES_PATH` / `MARKET_SENTINEL_RULES_PATH` 可指向外部文件。
除模型的类型校验外再做语义校验，配置写错时启动即报错（`RulesError`）。
"""

from __future__ import annotations

from collections.abc import Callable
from importlib import resources
from pathlib import Path
from typing import Final

from pydantic import BaseModel, ValidationError

from common.logging import get_logger
from contract import BOOSTER_IDS, PHASE_CODES, PIVOT_LEVELS, SENTINEL_CATS
from market.rules import RulesError
from market.rules.structure_model import StructureRules
from market.sentinel.registry import Registry, default_registry
from market.sentinel.types import CHANNEL_NAMES, EngineCfg

__all__ = [
    "DEFAULT_SENTINEL_RULES_FILE",
    "DEFAULT_STRUCTURE_RULES_FILE",
    "VERIFIED_COEFFICIENTS",
    "load_sentinel_rules",
    "load_structure_rules",
    "parse_sentinel_rules",
    "parse_structure_rules",
]

_log = get_logger(__name__)

DEFAULT_STRUCTURE_RULES_FILE: Final = "structure_v1.json"
DEFAULT_SENTINEL_RULES_FILE: Final = "sentinels_v1.json"
VERIFIED_COEFFICIENTS: Final = (0.25, 0.75, 1.15)
"""破位确认位 / TP1 / TP2 相对箱宽的系数：已用数值验证，规则文件里只能是这三个值。"""
_RANGE_TIMEFRAMES: Final = ("4h", "1h")
_PIVOT_TIMEFRAMES: Final = {"small": "4h", "mid": "1d", "large": "1w"}
_LADDER_SIDES: Final = {
    "range": "upcoming", "div_trap": "past", "pivot": "past", "breakout": "past",
}  # fmt: skip
_MAX_ERRORS_SHOWN: Final = 5


def _structure_problems(rules: StructureRules) -> list[str]:
    problems: list[str] = []
    brk = rules.breakout
    if (brk.confirm_w, brk.tp1_w, brk.tp2_w) != VERIFIED_COEFFICIENTS:
        problems.append(f"breakout 的三个系数必须是已验证的 {VERIFIED_COEFFICIENTS}")
    if rules.range.tol_w != brk.confirm_w:
        problems.append("range.tol_w 必须等于 breakout.confirm_w")
    if set(rules.range.timeframes) != set(_RANGE_TIMEFRAMES):
        problems.append(f"range.timeframes 的键必须是 {list(_RANGE_TIMEFRAMES)}")
    if any(tf.min_width_atr >= tf.max_width_atr for tf in rules.range.timeframes.values()):
        problems.append("range.timeframes 的 min_width_atr 必须小于 max_width_atr")
    if set(brk.vol_min_bars) != set(_RANGE_TIMEFRAMES):
        problems.append(f"breakout.vol_min_bars 的键必须是 {list(_RANGE_TIMEFRAMES)}")
    if not brk.vol_warm < brk.vol_hot:
        problems.append("breakout.vol_warm 必须小于 vol_hot")
    if not brk.golden_from_h < brk.golden_to_h <= brk.track_h:
        problems.append("breakout 须满足 golden_from_h < golden_to_h ≤ track_h")
    if rules.range.duration_short_pct >= rules.range.duration_long_pct:
        problems.append("range.duration_short_pct 必须小于 duration_long_pct")
    if set(rules.range.verdicts) != {"short", "typical", "long"}:
        problems.append("range.verdicts 的键必须是 short / typical / long")
    return problems


def _wave_problems(rules: StructureRules) -> list[str]:
    problems: list[str] = []
    wave = rules.wave
    if set(wave.phases) != set(PHASE_CODES):
        problems.append(f"wave.phases 的键必须是 {list(PHASE_CODES)}")
    if not wave.breakout_h < wave.expansion_h <= rules.breakout.track_h:
        problems.append("须满足 wave.breakout_h < wave.expansion_h ≤ breakout.track_h")
    if set(wave.boosters.labels) != set(BOOSTER_IDS):
        problems.append(f"wave.boosters.labels 的键必须是 {list(BOOSTER_IDS)}")
    if wave.boosters.min_base_days > wave.boosters.base_days:
        problems.append("wave.boosters.min_base_days 不能大于 base_days")
    levels = rules.pivots.levels
    if {name: lv.timeframe for name, lv in levels.items()} != _PIVOT_TIMEFRAMES:
        problems.append(f"pivots.levels 必须是 {_PIVOT_TIMEFRAMES}")
    if set(levels) != set(PIVOT_LEVELS):
        problems.append(f"pivots.levels 的键必须是 {list(PIVOT_LEVELS)}")
    if rules.pivots.show > rules.pivots.history_max:
        problems.append("pivots.show 不能大于 history_max")
    if rules.traps.strength_mid >= rules.traps.strength_strong:
        problems.append("traps.strength_mid 必须小于 strength_strong")
    sides = {cat_id: cat.side for cat_id, cat in rules.ladder.categories.items()}
    if sides != _LADDER_SIDES:
        problems.append(f"ladder.categories 必须是 {_LADDER_SIDES}")
    return problems


def _sentinel_problems(cfg: EngineCfg, registry: Registry) -> list[str]:
    problems: list[str] = []
    if set(cfg.rules) != set(registry.rule_ids):
        missing = sorted(set(registry.rule_ids) - set(cfg.rules))
        extra = sorted(set(cfg.rules) - set(registry.rule_ids))
        problems.append(f"rules 必须恰好覆盖已注册的规则: 缺 {missing}，多 {extra}")
    for spec in registry.specs:
        rule_cfg = cfg.rules.get(spec.rule_id)
        if rule_cfg is not None and not spec.params <= set(rule_cfg.params):
            lacking = sorted(spec.params - set(rule_cfg.params))
            problems.append(f"rules.{spec.rule_id}.params 缺少 {lacking}")
    if set(cfg.categories) != set(SENTINEL_CATS):
        problems.append(f"categories 的键必须是 {list(SENTINEL_CATS)}")
    if set(cfg.notify.channels) != set(CHANNEL_NAMES):
        problems.append(f"notify.channels 的键必须是 {list(CHANNEL_NAMES)}")
    if cfg.notify.backoff_base_s > cfg.notify.backoff_max_s:
        problems.append("notify.backoff_base_s 不能大于 backoff_max_s")
    if cfg.engine.max_per_round > cfg.engine.max_per_hour:
        problems.append("engine.max_per_round 不能大于 max_per_hour")
    if cfg.engine.counts_window_h > cfg.engine.recent_window_h:
        problems.append("engine.counts_window_h 不能大于 recent_window_h")
    return problems


def _parse[ModelT: BaseModel](
    model: type[ModelT], raw: str | bytes, problems: Callable[[ModelT], list[str]], what: str
) -> ModelT:
    try:
        rules = model.model_validate_json(raw)
    except ValidationError as exc:
        errors = [
            f"{'.'.join(str(part) for part in e['loc'])}: {e['msg']}"
            for e in exc.errors(include_input=False, include_url=False, include_context=False)
        ]
        shown = errors[:_MAX_ERRORS_SHOWN]
        _log.error("p2_rules_invalid", what=what, error_count=len(errors), errors=shown)
        raise RulesError(
            f"{what}规则文件不符合模型（共 {len(errors)} 处）: {'; '.join(shown)}"
        ) from exc
    found = problems(rules)
    if found:
        _log.error("p2_rules_inconsistent", what=what, problems=found)
        raise RulesError(f"{what}规则文件语义有误: {'; '.join(found)}")
    return rules


def _read(path: Path | None, default_file: str) -> bytes:
    try:
        if path is None:
            return resources.files("market.rules").joinpath(default_file).read_bytes()
        return path.read_bytes()
    except OSError as exc:
        _log.error("p2_rules_unreadable", path=str(path or default_file), error=str(exc))
        raise RulesError(f"读不到规则文件 {path or default_file}: {exc}") from exc


def parse_structure_rules(raw: str | bytes) -> StructureRules:
    """解析并校验结构规则 JSON。

    Raises:
        RulesError: JSON 非法、字段不符合模型、或语义约束不满足（含三个已验证系数被改动）。
    """
    return _parse(StructureRules, raw, lambda r: _structure_problems(r) + _wave_problems(r), "结构")


def parse_sentinel_rules(raw: str | bytes, registry: Registry | None = None) -> EngineCfg:
    """解析并校验哨兵规则 JSON；`registry` 缺省用 `default_registry()`。

    Raises:
        RulesError: JSON 非法、字段不符合模型、规则集合与注册表不一致、或某条规则缺阈值键。
    """
    reg = registry if registry is not None else default_registry()
    return _parse(EngineCfg, raw, lambda cfg: _sentinel_problems(cfg, reg), "哨兵")


def load_structure_rules(path: Path | None = None) -> StructureRules:
    """读取结构规则；`path` 为 None 时用包内的 `structure_v1.json`。

    Raises:
        RulesError: 文件读不到或内容有误。
    """
    rules = parse_structure_rules(_read(path, DEFAULT_STRUCTURE_RULES_FILE))
    _log.info("structure_rules_loaded", rule_version=rules.rule_version, path=str(path or ""))
    return rules


def load_sentinel_rules(path: Path | None = None) -> EngineCfg:
    """读取哨兵规则；`path` 为 None 时用包内的 `sentinels_v1.json`。

    Raises:
        RulesError: 文件读不到或内容有误。
    """
    cfg = parse_sentinel_rules(_read(path, DEFAULT_SENTINEL_RULES_FILE))
    _log.info(
        "sentinel_rules_loaded",
        rule_version=cfg.rule_version,
        rules=len(cfg.rules),
        enabled=sum(1 for rule in cfg.rules.values() if rule.enabled),
        path=str(path or ""),
    )
    return cfg
