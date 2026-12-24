"""把样例原始数据组装成完整、内部一致的 squeeze / core 信封。"""

from __future__ import annotations

from typing import Final

from contract.base import Exchange, StageCode
from contract.core import CoreBlock, DataHealth
from contract.envelope import BlockEnvelope, build_envelope
from contract.rules import SqueezeRules
from contract.samples.data import (
    CADENCE_S,
    CANDIDATES,
    GENERATED_MS,
    SIGNALS,
    WATCH_ENTERED_MIN,
    CandidateSeed,
    SignalSeed,
)
from contract.samples.rules_data import SAMPLE_RULES
from contract.samples.squeeze_p5 import stage_perf, trigger_hits
from contract.samples.squeeze_p6 import (
    bench_returns,
    can_pair,
    missing_factors,
    price_diff_pct,
    with_edges,
)
from contract.squeeze import (
    CandidateBrief,
    DualRow,
    ExchangeCounts,
    FactorScores,
    Outcome,
    RunInfo,
    SignalOutcomes,
    SignalRow,
    SqueezeBlock,
    SqueezeCandidate,
    StageStat,
    UnpairedRow,
)

_MIN_MS: Final = 60_000
_HOUR_MS: Final = 3_600_000
_RUN_STARTED_MS: Final = GENERATED_MS - 97_400
_RUN_FINISHED_MS: Final = GENERATED_MS - 1_800
_FILL_LAG_MIN: Final = 4
_STAGE_ORDER: Final[tuple[StageCode, ...]] = ("PUMPING", "IGNITE", "STEALTH", "WASHOUT", "WATCH")


def _inst_id(exchange: Exchange, sym: str) -> str:
    return f"{sym}USDT" if exchange == "binance" else f"{sym}-USDT-SWAP"


def _trade_url(exchange: Exchange, sym: str) -> str:
    if exchange == "binance":
        return f"https://www.binance.com/zh-CN/futures/{sym}USDT"
    return f"https://www.okx.com/zh-hans/trade-swap/{sym.lower()}-usdt-swap"


def _triggers(seed: CandidateSeed, rules: SqueezeRules) -> tuple[str, ...]:
    f1, f2, f3, f4, f5, f6 = seed.factors
    labels = rules.factors
    parts: list[str] = []
    if f1:
        spot = "" if seed.has_spot else "无现货"
        interval = f"费率 {seed.fr_int_h}h 一结" if seed.fr_int_h in (1, 4) else ""
        parts.append(f"{labels.f1.label}：{'，'.join(p for p in (spot, interval) if p)}")
    if f2 and seed.oi_m is not None:
        parts.append(f"{labels.f2.label}：OI/成交额 {seed.oi_m / seed.vol_24h_m:.2f}")
    if f3:
        doi = max(v for v in (seed.doi_24h_pct, seed.doi_48h_pct) if v is not None)
        parts.append(f"{labels.f3.label}：+{doi:.1f}%")
    if f4:
        parts.append(f"{labels.f4.label}：费率 {seed.funding_pct}%")
    if f5 and seed.top_ls is not None and seed.glb_ls:
        parts.append(f"{labels.f5.label}：大户/全体 {seed.top_ls / seed.glb_ls:.2f}")
    if f6:
        parts.append(f"{labels.f6.label}：30 日最大 3 日涨幅 {seed.max_3d_30d_pct}%")
    return tuple(parts) or ("未命中任何因子",)


def _cross_prio(a: CandidateSeed, b: CandidateSeed, rules: SqueezeRules) -> int:
    dual = rules.dual
    if a.stage in dual.strong_stages and b.stage in dual.strong_stages:
        return 4
    if a.funding_pct is None or b.funding_pct is None:
        return 1
    if max(a.funding_pct, b.funding_pct) <= dual.neg_funding_lte_pct:
        return 3
    if abs(a.funding_pct - b.funding_pct) >= dual.funding_diff_gte_pct:
        return 2
    return 1


def _stage_entered_ms(seed: CandidateSeed) -> int | None:
    """进入当前阶段的时刻：最近一条同阶段信号的触发时刻，没有信号的查 WATCH 表。"""
    key = (seed.exchange, seed.sym)
    ages = [s.age_min for s in SIGNALS if (s.exchange, s.sym) == key and s.stage == seed.stage]
    age_min = min(ages) if ages else WATCH_ENTERED_MIN.get(key)
    return None if age_min is None else GENERATED_MS - age_min * _MIN_MS


def _candidate(
    seed: CandidateSeed, peer: CandidateSeed | None, rules: SqueezeRules
) -> SqueezeCandidate:
    meta = next(s for s in rules.stages if s.code == seed.stage)
    prio = _cross_prio(seed, peer, rules) if peer else None
    tag = next(t for t in rules.dual.tags if t.prio == prio) if prio else None
    has_ls = seed.top_ls is not None and seed.glb_ls is not None and seed.glb_ls > 0
    return SqueezeCandidate(
        exchange=seed.exchange,
        sym=seed.sym,
        inst_id=_inst_id(seed.exchange, seed.sym),
        price=seed.price,
        chg_4h_pct=seed.chg_4h_pct,
        chg_24h_pct=seed.chg_24h_pct,
        vol_24h_m=seed.vol_24h_m,
        oi_m=seed.oi_m,
        oi_vol_ratio=None if seed.oi_m is None else round(seed.oi_m / seed.vol_24h_m, 4),
        doi_24h_pct=seed.doi_24h_pct,
        doi_48h_pct=seed.doi_48h_pct,
        has_spot=seed.has_spot,
        fr_int_h=seed.fr_int_h,
        funding_pct=seed.funding_pct,
        basis_pct=seed.basis_pct,
        top_ls=seed.top_ls,
        glb_ls=seed.glb_ls,
        ls_div=round(seed.top_ls / seed.glb_ls, 3) if has_ls else None,  # type: ignore[operator]
        taker_bs=seed.taker_bs,
        dd_7d_pct=seed.dd_7d_pct,
        max_3d_30d_pct=seed.max_3d_30d_pct,
        squeeze_score=min(rules.score_cap, sum(seed.factors)),
        factor_scores=FactorScores(
            **dict(zip(FactorScores.model_fields, seed.factors, strict=True))
        ),
        stage_code=seed.stage,
        stage_label=meta.label,
        triggers=_triggers(seed, rules),
        action_hint=meta.action_hint,
        rule_version=rules.rule_version,
        updated_ms=_RUN_FINISHED_MS,
        is_dual=peer is not None,
        cross_tag=tag.tag if tag else None,
        cross_prio=tag.prio if tag else None,
        peer_score=min(rules.score_cap, sum(peer.factors)) if peer else None,
        peer_stage=peer.stage if peer else None,
        trade_url=_trade_url(seed.exchange, seed.sym),
        trigger_hits=trigger_hits(seed, rules),
        stage_entered_ms=_stage_entered_ms(seed),
        missing_factors=missing_factors(seed),
    )


def _peer(seed: CandidateSeed, rules: SqueezeRules) -> CandidateSeed | None:
    """另一所的同代号候选；价差超过阈值的不算同一个币。"""
    return next(
        (
            other
            for other in CANDIDATES
            if other.sym == seed.sym
            and other.exchange != seed.exchange
            and can_pair(seed.price, other.price, rules)
        ),
        None,
    )


def _candidates(rules: SqueezeRules) -> tuple[SqueezeCandidate, ...]:
    rows = (_candidate(s, _peer(s, rules), rules) for s in CANDIDATES)
    return tuple(sorted(rows, key=lambda c: (-c.squeeze_score, c.sym, c.exchange)))


def _brief(c: SqueezeCandidate) -> CandidateBrief:
    return CandidateBrief(
        inst_id=c.inst_id,
        price=c.price,
        chg_24h_pct=c.chg_24h_pct,
        vol_24h_m=c.vol_24h_m,
        oi_m=c.oi_m,
        funding_pct=c.funding_pct,
        squeeze_score=c.squeeze_score,
        stage_code=c.stage_code,
        stage_label=c.stage_label,
        trade_url=c.trade_url,
    )


def _dual(candidates: tuple[SqueezeCandidate, ...]) -> tuple[DualRow, ...]:
    okx = {c.sym: c for c in candidates if c.exchange == "okx" and c.is_dual}
    rows: list[DualRow] = []
    for bn in (c for c in candidates if c.exchange == "binance" and c.is_dual):
        ok = okx[bn.sym]
        if bn.cross_tag is None or bn.cross_prio is None:  # pragma: no cover - is_dual 保证非空
            continue
        both = bn.funding_pct is not None and ok.funding_pct is not None
        diff = round(bn.funding_pct - ok.funding_pct, 6) if both else None  # type: ignore[operator]
        rows.append(
            DualRow(
                sym=bn.sym,
                cross_tag=bn.cross_tag,
                cross_prio=bn.cross_prio,
                binance=_brief(bn),
                okx=_brief(ok),
                funding_diff_pct=diff,
                price_diff_pct=price_diff_pct(bn.price, ok.price),
            )
        )
    return tuple(sorted(rows, key=lambda d: (-d.cross_prio, d.sym)))


def _unpaired(candidates: tuple[SqueezeCandidate, ...]) -> tuple[UnpairedRow, ...]:
    okx = {c.sym: c for c in candidates if c.exchange == "okx" and not c.is_dual}
    rows = (
        UnpairedRow(
            sym=bn.sym,
            binance=_brief(bn),
            okx=_brief(okx[bn.sym]),
            price_diff_pct=price_diff_pct(bn.price, okx[bn.sym].price),
        )
        for bn in candidates
        if bn.exchange == "binance" and not bn.is_dual and bn.sym in okx
    )
    return tuple(sorted(rows, key=lambda r: (-abs(r.price_diff_pct), r.sym)))


def _signal(index: int, seed: SignalSeed, rules: SqueezeRules) -> SignalRow:
    triggered_ms = GENERATED_MS - seed.age_min * _MIN_MS
    lag_ms = (rules.signals.settle_delay_min + _FILL_LAG_MIN) * _MIN_MS
    filled: list[Outcome | None] = []
    for h, (ret, mfe, mae) in zip(rules.signals.windows_h, seed.outcomes, strict=False):
        btc_ret, peers_ret = bench_returns(seed, h)
        outcome = Outcome(
            ret_pct=ret,
            mfe_pct=mfe,
            mae_pct=mae,
            filled_ms=triggered_ms + h * _HOUR_MS + lag_ms,
            btc_ret_pct=btc_ret,
            peers_ret_pct=peers_ret,
        )
        filled.append(outcome)
    h4, h24, h48, h72 = (filled + [None] * 4)[:4]
    return SignalRow(
        id=f"sig-{len(SIGNALS) - index:05d}",
        exchange=seed.exchange,
        sym=seed.sym,
        stage_code=seed.stage,
        score=seed.score,
        price=seed.price,
        triggered_ms=triggered_ms,
        outcomes=SignalOutcomes(h4=h4, h24=h24, h48=h48, h72=h72),
        prev_stage_code=seed.prev,
        given_up_h=seed.given_up_h,
    )


def _mean(values: list[float]) -> float:
    return round(sum(values) / len(values), 2)


def _stage_stat(stage: StageCode, signals: tuple[SignalRow, ...]) -> StageStat:
    mine = [s for s in signals if s.stage_code == stage]
    done = [s.outcomes.h24 for s in mine if s.outcomes.h24 is not None]
    if not done:
        return StageStat(
            stage_code=stage,
            count=len(mine),
            win_rate_24h_pct=None,
            avg_ret_24h_pct=None,
            avg_mfe_24h_pct=None,
            avg_mae_24h_pct=None,
            sample_24h=0,
        )
    wins = sum(1 for o in done if o.ret_pct > 0)
    return StageStat(
        stage_code=stage,
        count=len(mine),
        win_rate_24h_pct=round(wins / len(done) * 100, 1),
        avg_ret_24h_pct=_mean([o.ret_pct for o in done]),
        avg_mfe_24h_pct=_mean([o.mfe_pct for o in done]),
        avg_mae_24h_pct=_mean([o.mae_pct for o in done]),
        sample_24h=len(done),
    )


def build_squeeze_block() -> SqueezeBlock:
    """样例 squeeze 块 payload（确定性：每次调用结果相同）。"""
    rules = SAMPLE_RULES
    candidates = _candidates(rules)
    signals = tuple(_signal(i, seed, rules) for i, seed in enumerate(SIGNALS))
    run = RunInfo(
        id="run-20261219T095822Z",
        started_ms=_RUN_STARTED_MS,
        finished_ms=_RUN_FINISHED_MS,
        duration_ms=_RUN_FINISHED_MS - _RUN_STARTED_MS,
        rule_version=rules.rule_version,
        universe=ExchangeCounts(binance=542, okx=268),
        deep_scanned=ExchangeCounts(binance=150, okx=121),
        errors=("okx GLINT-USDT-SWAP 深扫失败：多空比接口超时",),
    )
    return SqueezeBlock(
        run=run,
        rules=rules,
        candidates=candidates,
        dual=_dual(candidates),
        signals=signals,
        stage_stats=tuple(_stage_stat(stage, signals) for stage in _STAGE_ORDER),
        stage_perf=with_edges(stage_perf(signals, rules), signals),
        unpaired=_unpaired(candidates),
    )


def build_core_block() -> CoreBlock:
    """样例 core 块 payload：两个正常源、一个降级源、一条公告。"""
    return CoreBlock(
        data_health=(
            DataHealth(
                source="binance.rest",
                ok=True,
                last_ok_ms=GENERATED_MS - 2_400,
                latency_ms=142,
                error=None,
            ),
            DataHealth(
                source="okx.rest",
                ok=True,
                last_ok_ms=GENERATED_MS - 3_100,
                latency_ms=218,
                error=None,
            ),
            DataHealth(
                source="okx.rubik",
                ok=False,
                last_ok_ms=GENERATED_MS - 25 * _MIN_MS,
                latency_ms=None,
                error="HTTP 429：触发限流，下一轮重试",
            ),
        ),
        notices=("OKX 多空比数据暂时延迟，筹码背离因子可能偏低。",),
    )


def build_squeeze_envelope() -> BlockEnvelope[SqueezeBlock]:
    """样例 squeeze 信封。"""
    return build_envelope(
        "squeeze", build_squeeze_block(), generated_ms=GENERATED_MS, cadence_s=CADENCE_S
    )


def build_core_envelope() -> BlockEnvelope[CoreBlock]:
    """样例 core 信封。"""
    return build_envelope(
        "core", build_core_block(), generated_ms=GENERATED_MS, cadence_s=CADENCE_S
    )
