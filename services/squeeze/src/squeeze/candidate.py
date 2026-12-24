"""评分管线的纯函数入口：`(MarketRow, DeepRow, has_spot, rules) -> SqueezeCandidate`。

不碰网络与时钟；`updated_ms` 由调用方（扫描编排）传入。双所字段先留空，由 `squeeze.merge` 填；
进入阶段的时刻也留空，由 `squeeze.spells` 填。
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from types import MappingProxyType
from typing import Any, Final

from contract import SqueezeCandidate, SqueezeRules, TriggerHit
from squeeze.domain import DeepRow, Exchange, MarketRow
from squeeze.metrics import USD_PER_M, Metrics, compute_metrics
from squeeze.scoring import ScoreInput, ScoreResult, score_all
from squeeze.stage import decide_stage, stage_meta
from squeeze.texts import build_action_hint, build_triggers

_VOL_DIGITS: Final = 4
_DISPLAY_DIGITS: Final = 4  # 涨跌幅与多空比的展示精度；评分与阶段判定用的也是舍入后的值

# 交易页外链模板：格式未对照交易所官方文档核实，上线前需人工点开确认。
_TRADE_URLS: Final[Mapping[Exchange, str]] = MappingProxyType(
    {
        "binance": "https://www.binance.com/zh-CN/futures/{inst_id}",
        "okx": "https://www.okx.com/zh-hans/trade-swap/{inst_id_lower}",
    }
)

# 双所字段的初值；两所都入围时由 `squeeze.merge` 覆盖。
_NOT_DUAL: Final[Mapping[str, Any]] = MappingProxyType(
    {
        "is_dual": False,
        "cross_tag": None,
        "cross_prio": None,
        "peer_score": None,
        "peer_stage": None,
    }
)


def trade_url(exchange: Exchange, inst_id: str) -> str:
    """交易所合约交易页外链。"""
    return _TRADE_URLS[exchange].format(inst_id=inst_id, inst_id_lower=inst_id.lower())


def _rounded(value: float | None) -> float | None:
    return None if value is None else round(value, _DISPLAY_DIGITS)


def _score_input(deep: DeepRow, has_spot: bool, m: Metrics) -> ScoreInput:
    return ScoreInput(
        has_spot=has_spot,
        fr_int_h=deep.fr_int_h,
        oi_m=m.oi_m,
        oi_vol_ratio=m.oi_vol_ratio,
        doi_24h_pct=m.doi_24h_pct,
        doi_48h_pct=m.doi_48h_pct,
        funding_pct=m.funding_pct,
        basis_pct=m.basis_pct,
        ls_div=m.ls_div,
        glb_ls=_rounded(deep.glb_ls),
        max_3d_30d_pct=m.max_3d_30d_pct,
        dd_7d_pct=m.dd_7d_pct,
    )


def _trigger_hits(result: ScoreResult) -> tuple[TriggerHit, ...]:
    """命中项的结构化版本，与中文说明同源、同序。"""
    return tuple(TriggerHit(code=h.code, score=h.score, value=h.value) for h in result.hits)


def build_candidate(
    market: MarketRow, deep: DeepRow, has_spot: bool, rules: SqueezeRules, *, updated_ms: int
) -> SqueezeCandidate:
    """对一个合约算指标、评分、判阶段、生成文案。

    Raises:
        ValueError: 两行不是同一个合约。
        pydantic.ValidationError: 输入违反契约（如价格非正）。
    """
    if (market.exchange, market.inst_id) != (deep.exchange, deep.inst_id):
        raise ValueError(
            f"粗筛行与深扫行不匹配: {market.exchange}:{market.inst_id} vs "
            f"{deep.exchange}:{deep.inst_id}"
        )
    m = compute_metrics(market, deep, updated_ms)
    result = score_all(_score_input(deep, has_spot, m), rules)
    chg_24h_pct = round(market.chg_24h_pct, _DISPLAY_DIGITS)
    stage = decide_stage(
        chg_24h_pct=chg_24h_pct,
        score=result.total,
        max_3d_30d_pct=m.max_3d_30d_pct,
        dd_7d_pct=m.dd_7d_pct,
        thresholds=rules.stage_thresholds,
    )
    return SqueezeCandidate(
        exchange=market.exchange,
        sym=market.sym,
        inst_id=market.inst_id,
        price=market.price,
        chg_24h_pct=chg_24h_pct,
        vol_24h_m=round(market.vol_24h_usd / USD_PER_M, _VOL_DIGITS),
        has_spot=has_spot,
        fr_int_h=deep.fr_int_h,
        top_ls=_rounded(deep.top_ls),
        glb_ls=_rounded(deep.glb_ls),
        taker_bs=_rounded(deep.taker_bs),
        **dataclasses.asdict(m),
        squeeze_score=result.total,
        factor_scores=result.factor_scores,
        stage_code=stage,
        stage_label=stage_meta(stage, rules).label,
        triggers=build_triggers(result, rules),
        trigger_hits=_trigger_hits(result),
        action_hint=build_action_hint(stage, result, rules),
        rule_version=rules.rule_version,
        updated_ms=updated_ms,
        trade_url=trade_url(market.exchange, market.inst_id),
        **_NOT_DUAL,
    )
