"""粗筛（规格 4.2，自定基线）：从全市场行情里挑出值得深扫的合约。纯函数。

入围 = 24h 成交额达标，且满足任一：|24h 涨跌| 够大、费率够负、无现货、成交额排名靠前。
超过深扫上限时，先留命中「具体条件」（涨跌 / 费率 / 无现货）多的，再按成交额从大到小。
"""

from __future__ import annotations

from collections.abc import Collection, Sequence

from contract import PrefilterRules
from squeeze.domain import MarketRow


def _specific_hits(row: MarketRow, spot_bases: Collection[str], rule: PrefilterRules) -> int:
    """命中了几个具体条件（不含成交额排名）。"""
    return sum(
        (
            abs(row.chg_24h_pct) >= rule.abs_chg_24h_gte_pct,
            row.funding_pct is not None and row.funding_pct <= rule.funding_lte_pct,
            rule.include_no_spot and row.sym not in spot_bases,
        )
    )


def select_for_deep(
    rows: Sequence[MarketRow], spot_bases: Collection[str], rule: PrefilterRules
) -> tuple[MarketRow, ...]:
    """返回入围深扫的行，按优先级排序，至多 `rule.deep_scan_limit` 条。

    价格非正的行（脏数据）直接丢弃。
    """
    valid = [r for r in rows if r.price > 0]
    by_volume = sorted(valid, key=lambda r: -r.vol_24h_usd)
    top_ids = {r.inst_id for r in by_volume[: rule.top_vol_rank]}
    scored = [(r, _specific_hits(r, spot_bases, rule)) for r in by_volume]
    admitted = [
        (r, hits)
        for r, hits in scored
        if r.vol_24h_usd >= rule.min_vol_24h_usd and (hits > 0 or r.inst_id in top_ids)
    ]
    ranked = sorted(admitted, key=lambda pair: -pair[1])  # 稳定排序：同分保持成交额顺序
    return tuple(r for r, _ in ranked[: rule.deep_scan_limit])
