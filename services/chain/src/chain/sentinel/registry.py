"""P3 哨兵规则的注册表（规格第 10 节的 10 条，加 P6 规格 4.2 的加减仓一条）。"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Final

from chain.rules.chain_sentinels import CHAIN_RULE_CATS, CHAIN_RULE_IDS, CHAIN_RULE_PARAMS
from chain.sentinel.rules.big_taker_trade import big_taker_trade
from chain.sentinel.rules.cex_batch_new import cex_batch_new
from chain.sentinel.rules.cex_batch_state import cex_batch_state
from chain.sentinel.rules.cex_tilt_consensus import cex_tilt_consensus
from chain.sentinel.rules.chain_data_health import chain_data_health
from chain.sentinel.rules.hl_liq_magnet import hl_liq_magnet
from chain.sentinel.rules.hl_liq_wall_near import hl_liq_wall_near
from chain.sentinel.rules.hl_smart_adjust import hl_smart_adjust
from chain.sentinel.rules.hl_smart_move import hl_smart_move
from chain.sentinel.rules.hl_whale_liq import hl_whale_liq
from chain.sentinel.rules.liq_est_sweep import liq_est_sweep
from chain.sentinel.snapshot import ChainDataKind, ChainSnapshot
from sentinelkit import Evaluate, Registry, RegistryError, RuleSpec

__all__ = ["default_registry"]

_RULES: Final[Mapping[str, tuple[ChainDataKind, Evaluate[ChainSnapshot]]]] = MappingProxyType(
    {
        "hl_smart_move": ("hl", hl_smart_move),
        "hl_smart_adjust": ("hl", hl_smart_adjust),
        "hl_whale_liq": ("hl", hl_whale_liq),
        "hl_liq_magnet": ("hl", hl_liq_magnet),
        "hl_liq_wall_near": ("hl", hl_liq_wall_near),
        "cex_batch_new": ("cex", cex_batch_new),
        "cex_batch_state": ("cex", cex_batch_state),
        "cex_tilt_consensus": ("cex", cex_tilt_consensus),
        "liq_est_sweep": ("liq_est", liq_est_sweep),
        "big_taker_trade": ("big_trades", big_taker_trade),
        "chain_data_health": ("health", chain_data_health),
    }
)
"""规则标识 → （依赖的数据种类，规则函数）。"""


def _spec(rule_id: str) -> RuleSpec[ChainSnapshot, ChainDataKind]:
    kind, evaluate = _RULES[rule_id]
    return RuleSpec[ChainSnapshot, ChainDataKind](
        rule_id=rule_id,
        cat=CHAIN_RULE_CATS[rule_id],
        needs=frozenset({kind}),
        params=CHAIN_RULE_PARAMS[rule_id],
        evaluate=evaluate,
    )


def default_registry() -> Registry[ChainSnapshot, ChainDataKind]:
    """十一条规则，顺序同 `CHAIN_RULE_IDS`；类别与阈值键取自 `CHAIN_RULE_CATS` 与
    `CHAIN_RULE_PARAMS`。

    运行时用法：`sentinelkit.evaluate_rules`（`available` 传 `available_kinds(snapshot)`）→
    `sentinelkit.run` → 落库 → `sentinelkit.notify` 推送。对快照的要求见 `chain.sentinel.rules`。

    Raises:
        RegistryError: 已实现的规则与规则文件登记的标识不一致。
    """
    if set(_RULES) != set(CHAIN_RULE_IDS):
        missing = sorted(set(CHAIN_RULE_IDS) - set(_RULES))
        extra = sorted(set(_RULES) - set(CHAIN_RULE_IDS))
        raise RegistryError(f"注册的规则与 CHAIN_RULE_IDS 不一致: 缺 {missing}，多 {extra}")
    return Registry(_spec(rule_id) for rule_id in CHAIN_RULE_IDS)
