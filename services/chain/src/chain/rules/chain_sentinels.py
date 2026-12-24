"""链上哨兵规则文件 `chain_sentinels_v1.json` 的登记表、加载与校验（自定基线）。

模型用 `sentinelkit.EngineCfg`（frozen，extra=forbid）；这里登记本服务有哪些规则、各要哪些阈值，
并校验阈值的取值范围，配置写错时启动即报错。

- 注册表（`chain/sentinel/`）的 `RuleSpec.cat` / `params` 直接取 `CHAIN_RULE_CATS` /
  `CHAIN_RULE_PARAMS`，不要另抄一份。
- 「连续几轮」「持续多久」由运行时累计进快照，阈值仍在规则文件里，由规则自己比较。
- 批次状态集合、「未校准固定 info」「方向不明不发」属于规则语义，写在规则代码里，不做成阈值。
"""

from __future__ import annotations

from collections.abc import Mapping
from importlib import resources
from pathlib import Path
from types import MappingProxyType
from typing import Final

from common.logging import get_logger
from contract import SentinelCat
from sentinelkit import EngineCfg, RuleCfg, RuleFileError, parse_engine_cfg

__all__ = [
    "CHAIN_RULE_CATS",
    "CHAIN_RULE_IDS",
    "CHAIN_RULE_PARAMS",
    "DEFAULT_CHAIN_SENTINELS_FILE",
    "load_chain_sentinels",
    "parse_chain_sentinels",
]

_log = get_logger(__name__)

DEFAULT_CHAIN_SENTINELS_FILE: Final = "chain_sentinels_v1.json"

CHAIN_RULE_CATS: Final[Mapping[str, SentinelCat]] = MappingProxyType(
    {
        "hl_smart_move": "positioning",
        "hl_smart_adjust": "positioning",
        "hl_whale_liq": "positioning",
        "hl_liq_magnet": "positioning",
        "hl_liq_wall_near": "market",
        "cex_batch_new": "positioning",
        "cex_batch_state": "positioning",
        "cex_tilt_consensus": "positioning",
        "liq_est_sweep": "market",
        "big_taker_trade": "market",
        "chain_data_health": "system",
    }
)
"""规则标识 → 事件类别；顺序即求值顺序。"""

CHAIN_RULE_IDS: Final[tuple[str, ...]] = tuple(CHAIN_RULE_CATS)

CHAIN_RULE_PARAMS: Final[Mapping[str, frozenset[str]]] = MappingProxyType(
    {
        "hl_smart_move": frozenset({"min_usd"}),
        "hl_smart_adjust": frozenset({"min_usd"}),
        "hl_whale_liq": frozenset({"min_usd", "alert_usd"}),
        "hl_liq_magnet": frozenset({"rounds"}),
        "hl_liq_wall_near": frozenset({"top_n", "dist_pct", "min_usd"}),
        "cex_batch_new": frozenset(),
        "cex_batch_state": frozenset(),
        "cex_tilt_consensus": frozenset(),
        "liq_est_sweep": frozenset(),
        "big_taker_trade": frozenset({"window_min", "min_usd", "min_tier"}),
        "chain_data_health": frozenset(
            {
                "coverage_min_pct",
                "coverage_low_min",
                "hl_429_min_count",
                "leaderboard_max_age_h",
                "marketdb_bad_min",
            }
        ),
    }
)
"""规则标识 → 必需的阈值键；规则文件的 `params` 必须恰好是这些键。"""

_DAY_MIN: Final = 1_440
_MINUTE_S: Final = 60
_INTEGER_PARAMS: Final = frozenset(
    {"rounds", "top_n", "min_tier", "window_min", "hl_429_min_count"}
)
_MAX_BY_PARAM: Final[Mapping[str, float]] = MappingProxyType(
    {
        "dist_pct": 100,
        "coverage_min_pct": 100,
        "min_tier": 3,  # 大额成交只分 1 / 2 / 3 档
    }
)


def _value_problems(where: str, name: str, value: float) -> list[str]:
    problems: list[str] = []
    if value <= 0:
        problems.append(f"{where}.{name} 必须大于 0")
    if name in _INTEGER_PARAMS and not float(value).is_integer():
        problems.append(f"{where}.{name} 必须是整数")
    upper = _MAX_BY_PARAM.get(name)
    if upper is not None and value > upper:
        problems.append(f"{where}.{name} 不能大于 {upper:g}")
    return problems


def _window_problems(taker: RuleCfg) -> list[str]:
    """大额成交的窗口：能对齐 UTC，且去重期盖得住一个窗口在快照里停留的时间。"""
    window_min = taker.param("window_min")
    where = "rules.big_taker_trade"
    problems: list[str] = []
    if window_min > 0 and _DAY_MIN % window_min:
        problems.append(f"{where}.params.window_min 必须能整除 {_DAY_MIN}，窗口才对得齐 UTC")
    if taker.dedup_s < window_min * _MINUTE_S:
        problems.append(f"{where}.dedup_s 不能小于 window_min（换算成秒），否则同一窗口会重复报")
    return problems


def _threshold_problems(cfg: EngineCfg) -> list[str]:
    """阈值取值范围的问题；调用前已确认每条规则的阈值键齐全。"""
    problems = [
        problem
        for rule_id in CHAIN_RULE_IDS
        for name, value in cfg.rule(rule_id).params.items()
        for problem in _value_problems(f"rules.{rule_id}.params", name, value)
    ]
    whale_liq = cfg.rule("hl_whale_liq")
    if whale_liq.param("alert_usd") < whale_liq.param("min_usd"):
        problems.append("rules.hl_whale_liq.params.alert_usd 不能小于 min_usd")
    if cfg.rule("hl_smart_adjust").param("min_usd") < cfg.rule("hl_smart_move").param("min_usd"):
        problems.append(
            "rules.hl_smart_adjust.params.min_usd 不能小于 hl_smart_move 的：加减仓比开平仓频繁得多"
        )
    return [*problems, *_window_problems(cfg.rule("big_taker_trade"))]


def _read(path: Path | None) -> bytes:
    try:
        if path is None:
            return (
                resources.files("chain.rules").joinpath(DEFAULT_CHAIN_SENTINELS_FILE).read_bytes()
            )
        return path.read_bytes()
    except OSError as exc:
        shown = str(path or DEFAULT_CHAIN_SENTINELS_FILE)
        _log.error("chain_sentinel_rules_unreadable", path=shown, error=str(exc))
        raise RuleFileError(f"读不到哨兵规则文件 {shown}: {exc}") from exc


def parse_chain_sentinels(raw: str | bytes) -> EngineCfg:
    """解析并校验链上哨兵规则 JSON。

    Raises:
        RuleFileError: JSON 非法、字段不符合模型、规则集合或阈值键对不上、阈值超出取值范围。
    """
    return parse_engine_cfg(raw, CHAIN_RULE_PARAMS, extra_checks=_threshold_problems)


def load_chain_sentinels(path: Path | None = None) -> EngineCfg:
    """读取链上哨兵规则；`path` 为 None 时用包内的 `chain_sentinels_v1.json`。

    Raises:
        RuleFileError: 文件读不到或内容有误。
    """
    cfg = parse_chain_sentinels(_read(path))
    _log.info(
        "chain_sentinel_rules_loaded",
        rule_version=cfg.rule_version,
        rules=len(cfg.rules),
        enabled=sum(1 for rule in cfg.rules.values() if rule.enabled),
        path=str(path or ""),
    )
    return cfg
