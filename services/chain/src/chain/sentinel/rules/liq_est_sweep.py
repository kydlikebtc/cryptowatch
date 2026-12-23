"""规则 `liq_est_sweep`：强的清算估算带被价格扫过（规格第 10 节，模型口径见 7.3 / 7.4）。"""

from __future__ import annotations

from collections.abc import Sequence

from chain.sentinel.snapshot import ChainSnapshot
from chain.sentinel.texts import MISSING, PROFILE_LABELS, SIDE_LABELS, fmt_m, fmt_price, fmt_utc
from common.logging import get_logger
from contract import LiqEstBlock, SweptBand
from sentinelkit import Candidate, RuleCfg

__all__ = ["liq_est_sweep"]

_log = get_logger(__name__)

RULE_ID = "liq_est_sweep"
type _SweepKey = tuple[str, str, int]
"""一次扫除：（参数档，方向，首个桶的时刻）。"""


def _key(row: SweptBand) -> _SweepKey:
    return row.profile, row.side, row.ts_ms


def _strength_before(row: SweptBand, before: LiqEstBlock) -> str | None:
    """被扫价位在上一份块里属于哪个强度的带；那时没有这条带为 None。"""
    for profile in before.profiles:
        if profile.id != row.profile:
            continue
        for band in profile.bands:
            if band.side == row.side and band.px_lo <= row.px < band.px_hi:
                return band.strength
    return None


def _fresh_strong(now: LiqEstBlock, before: LiqEstBlock) -> dict[_SweepKey, list[SweptBand]]:
    """本轮新增、且被扫前是 high 的记录，按「一次扫除」归组。"""
    seen = {(*_key(row), row.px) for row in before.swept}
    groups: dict[_SweepKey, list[SweptBand]] = {}
    for row in now.swept:
        if (*_key(row), row.px) in seen:
            continue
        strength = _strength_before(row, before)
        if strength == "high":
            groups.setdefault(_key(row), []).append(row)
            continue
        _log.debug(
            "liq_est_sweep_skipped",
            profile=row.profile, side=row.side, px=row.px, ts_ms=row.ts_ms, strength=strength,
        )  # fmt: skip
    return groups


def _actual(row: SweptBand) -> str:
    """实际强平额；含抽样流时只是下限，带「≥」。"""
    if row.actual_usd_m is None:
        return MISSING
    return f"{'≥ ' if row.actual_lower_bound else ''}{fmt_m(row.actual_usd_m)}"


def _actual_line(row: SweptBand) -> str:
    if row.actual_usd_m is None:
        return "触及前后的实际强平额暂缺"
    return f"触及前后的实际强平额，截至本轮 {_actual(row)}（同侧、各所合计）"


def _candidate(
    key: _SweepKey, rows: Sequence[SweptBand], block: LiqEstBlock, rule_cfg: RuleCfg
) -> Candidate:
    lead = max(rows, key=lambda row: (row.rel, row.px))
    calibrated = block.calibration.status == "calibrated"
    model = fmt_m(lead.model_usd_m) if calibrated else "未校准"
    others = f"；同时另有 {len(rows) - 1} 条强带被扫" if len(rows) > 1 else ""
    side, profile = SIDE_LABELS[lead.side], PROFILE_LABELS[lead.profile]
    note = f"模型预计额 {model}" if calibrated else "模型尚未校准，不给预计金额"
    return Candidate(
        rule_id=RULE_ID,
        dir=-1 if lead.side == "long" else 1,
        severity=rule_cfg.severity if calibrated else "info",
        title=f"模型：{side}清算估算带被扫",
        lines=(
            f"{profile} {fmt_price(lead.px)} 一带，被扫前相对强度 {lead.rel:.0f}{others}",
            _actual_line(lead),
            f"{note}；估算带由 OI 增量与假设杠杆推算，不是真实持仓",
        ),
        kv=(
            ("参数档", profile),
            ("方向", side),
            ("价位", fmt_price(lead.px)),
            ("相对强度", f"{lead.rel:.0f}"),
            ("模型预计额", model),
            ("实际强平额", _actual(lead)),
            ("被扫时刻", fmt_utc(lead.ts_ms)),
            ("口径", "模型估算，强度只在同一张图内可比"),
        ),
        dedup_key=f"{RULE_ID}:{':'.join(str(part) for part in key)}",
        price=block.price,
    )


def liq_est_sweep(
    snapshot: ChainSnapshot, prev_snapshot: ChainSnapshot | None, rule_cfg: RuleCfg
) -> list[Candidate]:
    """`high` 强度的估算带被扫，附实际强平额对照。

    `SweptBand` 本身不带强度，由上一份块里同档、同侧、包含该价位的带得出；找不到或只是 med 的不报。
    同档同侧、同一个桶开始的几条并成一个事件，列出最强的一条。没有上一轮、或上一轮没有该块时不出。

    校准状态不是 `calibrated`（含 `stale`）时严重度固定 info、不出现任何模型金额；校准后取规则文件的
    严重度并给出模型预计额。标题始终注明「模型」。事件在扫到的当轮就出，那时触及之后的强平还没走完，
    所以实际强平额写「截至本轮」。

    dir：多头带被扫（价格下行）-1，空头带 1。dedup_key：`liq_est_sweep:{档}:{方向}:{首个桶的时刻}`
    ——不含价位，因为连续扫过几个桶时合并记录的最重价位会移动。
    """
    if snapshot.liq_est is None or prev_snapshot is None or prev_snapshot.liq_est is None:
        return []
    block = snapshot.liq_est
    groups = _fresh_strong(block, prev_snapshot.liq_est)
    return [_candidate(key, rows, block, rule_cfg) for key, rows in groups.items()]
