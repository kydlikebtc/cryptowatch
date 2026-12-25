"""评分管线的纯函数入口：`(MarketRow, DeepRow, has_spot, rules) -> SqueezeCandidate`。

分两步：`measure` 把行情加工成与规则无关的 `Facts`，`score_facts` 按规则评分、判阶段、写文案。
留存下来的正是 `Facts`，离线重打分走的也是 `score_facts`，所以同一份输入、同一份规则必然得到同样的
分数与阶段。

不碰网络与时钟；`updated_ms` 由调用方（扫描编排）传入。双所字段先留空，由 `squeeze.merge` 填；
进入阶段的时刻也留空，由 `squeeze.spells` 填。
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Final

from contract import SqueezeCandidate, SqueezeRules, TriggerHit
from squeeze.domain import DeepRow, Exchange, MarketRow
from squeeze.metrics import USD_PER_M, compute_metrics
from squeeze.scoring import ScoreInput, ScoreResult, missing_factors, score_all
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

# 双所字段的初值；两所都上榜时由 `squeeze.merge` 覆盖。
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


@dataclass(frozen=True, slots=True)
class Facts:
    """一个合约在一轮里的全部测量值，与评分规则无关；数值已舍入到展示精度，评分用的就是它们。

    除 `spot_known` 外，字段名、单位与 `SqueezeCandidate` 相同。
    """

    exchange: Exchange
    sym: str
    inst_id: str
    price: float
    chg_24h_pct: float
    vol_24h_m: float
    has_spot: bool
    spot_known: bool
    """现货清单这一轮取没取到；没取到时 `has_spot` 一律按有现货算。"""
    fr_int_h: int | None
    top_ls: float | None
    glb_ls: float | None
    taker_bs: float | None
    chg_4h_pct: float | None
    oi_m: float | None
    oi_vol_ratio: float | None
    doi_24h_pct: float | None
    doi_48h_pct: float | None
    funding_pct: float | None
    basis_pct: float | None
    ls_div: float | None
    dd_7d_pct: float | None
    max_3d_30d_pct: float | None

    @property
    def score_input(self) -> ScoreInput:
        """其中评分要用的那几项。"""
        return ScoreInput(**{f.name: getattr(self, f.name) for f in dataclasses.fields(ScoreInput)})


def _trigger_hits(result: ScoreResult) -> tuple[TriggerHit, ...]:
    """命中项的结构化版本，与中文说明同源、同序。"""
    return tuple(TriggerHit(code=h.code, score=h.score, value=h.value) for h in result.hits)


def measure(
    market: MarketRow,
    deep: DeepRow,
    has_spot: bool,
    *,
    spot_known: bool,
    now_ms: int,
    past_price: float | None = None,
) -> Facts:
    """由粗筛行与深扫行算出全部测量值；`past_price` 是 4 小时前的真实价，没有为 None。

    Raises:
        ValueError: 两行不是同一个合约。
    """
    if (market.exchange, market.inst_id) != (deep.exchange, deep.inst_id):
        raise ValueError(
            f"粗筛行与深扫行不匹配: {market.exchange}:{market.inst_id} vs "
            f"{deep.exchange}:{deep.inst_id}"
        )
    return Facts(
        exchange=market.exchange,
        sym=market.sym,
        inst_id=market.inst_id,
        price=market.price,
        chg_24h_pct=round(market.chg_24h_pct, _DISPLAY_DIGITS),
        vol_24h_m=round(market.vol_24h_usd / USD_PER_M, _VOL_DIGITS),
        has_spot=has_spot,
        spot_known=spot_known,
        fr_int_h=deep.fr_int_h,
        top_ls=_rounded(deep.top_ls),
        glb_ls=_rounded(deep.glb_ls),
        taker_bs=_rounded(deep.taker_bs),
        **dataclasses.asdict(compute_metrics(market, deep, now_ms, past_price=past_price)),
    )


def score_facts(facts: Facts, rules: SqueezeRules, *, updated_ms: int) -> SqueezeCandidate:
    """按规则评分、判阶段、生成文案。

    Raises:
        pydantic.ValidationError: 测量值违反契约（如价格非正）。
    """
    result = score_all(facts.score_input, rules)
    stage = decide_stage(
        chg_24h_pct=facts.chg_24h_pct,
        score=result.total,
        max_3d_30d_pct=facts.max_3d_30d_pct,
        dd_7d_pct=facts.dd_7d_pct,
        thresholds=rules.stage_thresholds,
    )
    measured = dataclasses.asdict(facts)
    spot_known = measured.pop("spot_known")
    return SqueezeCandidate(
        **measured,
        squeeze_score=result.total,
        factor_scores=result.factor_scores,
        stage_code=stage,
        stage_label=stage_meta(stage, rules).label,
        triggers=build_triggers(result, rules),
        trigger_hits=_trigger_hits(result),
        action_hint=build_action_hint(stage, result, rules),
        rule_version=rules.rule_version,
        updated_ms=updated_ms,
        trade_url=trade_url(facts.exchange, facts.inst_id),
        missing_factors=missing_factors(facts.score_input, spot_known=spot_known),
        **_NOT_DUAL,
    )


def build_candidate(
    market: MarketRow,
    deep: DeepRow,
    has_spot: bool,
    rules: SqueezeRules,
    *,
    updated_ms: int,
    spot_known: bool = True,
) -> SqueezeCandidate:
    """对一个合约算指标、评分、判阶段、生成文案。

    Raises:
        ValueError: 两行不是同一个合约。
        pydantic.ValidationError: 输入违反契约（如价格非正）。
    """
    facts = measure(market, deep, has_spot, spot_known=spot_known, now_ms=updated_ms)
    return score_facts(facts, rules, updated_ms=updated_ms)
