"""契约样例的梯度图与真实计算器对拍：用样例的各块与同一组种子去算，条目必须逐条相同。"""

from __future__ import annotations

from typing import Final

from contract import LadderBlock, LadderItem
from contract.samples import (
    build_derivatives_block,
    build_ladder_block,
    build_options_block,
    build_pivots_block,
    build_range_block,
    build_structure_block,
)
from contract.samples import sentinels_data as data
from contract.samples import structure_data as sd
from contract.samples.data import GENERATED_MS
from contract.samples.sentinels_structure import divergence_key, trap_key
from market.calc.ladder import build_ladder_block as build_ladder
from market.calc.states import BreakoutTrack
from market.calc.types_p2 import LadderExtras
from market.domain_p2 import Divergence, Trap
from market.rules import load_rules
from market.rules.p2 import load_structure_rules

SAMPLE: Final[LadderBlock] = build_ladder_block()
H: Final = 3_600_000


def _ago(hours: float) -> int:
    return GENERATED_MS - round(hours * H)


def _track() -> BreakoutTrack:
    """样例 1H 箱体的那次破位。"""
    info = build_range_block().range_1h
    brk, box = info.breakout, info.prev_range
    assert brk is not None
    assert box is not None
    return BreakoutTrack(
        timeframe="1h", box_start_ms=box.start_ms, high=box.high, low=box.low, dir=brk.dir,
        brk_px=brk.brk_px, tp1=brk.tp1, tp2=brk.tp2, brk_ms=brk.brk_ms,
        break_close=sd.BREAKOUT_1H[2], vol_rel=brk.vol_rel, vol_tag=brk.vol_tag,
        extreme_px=sd.BREAKOUT_1H[1],
    )  # fmt: skip


def _divergence() -> Divergence:
    _, second_px, ago_h, _ = sd.DIVERGENCE
    seed = data.DIVERGENCE
    return Divergence(
        divergence_key(), "bearish", -1, _ago(seed.first_ago_h), seed.first_px, seed.first_cvd,
        _ago(ago_h + 1), second_px, seed.second_cvd, _ago(ago_h), seed.vol_rel, "tentative",
        _ago(ago_h), _ago(ago_h - 6),
    )  # fmt: skip


def _trap() -> Trap:
    _, _, zone_lo, zone_hi, entry_h, trapped_h, _ = sd.TRAP
    seed = data.TRAP
    return Trap(
        trap_key(), "binance", "long", _ago(entry_h + 4), _ago(entry_h), zone_lo, zone_hi,
        seed.oi_delta, seed.oi_p90, seed.net, "mid", seed.strength_ratio, "trapped",
        _ago(trapped_h), "open", _ago(entry_h - 72),
    )  # fmt: skip


def _built() -> LadderBlock:
    rules, structure = load_rules(), load_structure_rules()
    extras = LadderExtras(
        GENERATED_MS, build_range_block(), build_pivots_block(), (_track(),), (_divergence(),),
        (_trap(),), structure.ladder, structure.breakout, structure.rule_version,
    )  # fmt: skip
    return build_ladder(
        SAMPLE.price, build_structure_block(), build_options_block(), build_derivatives_block(),
        rules.ladder, rules.rule_version, extras,
    )  # fmt: skip


def _rounded(item: LadderItem) -> LadderItem:
    """目标位由浮点乘加得来，两边的末位可能不同；画面上只到个位。"""
    return item.model_copy(update={"price": round(item.price, 6)})


def test_the_sample_ladder_is_what_the_calculator_really_builds() -> None:
    built = _built()
    for side in ("upcoming", "past"):
        got, want = getattr(built, side), getattr(SAMPLE, side)
        assert [_rounded(i) for i in got] == [_rounded(i) for i in want]
    assert built.categories == SAMPLE.categories
    assert (built.bucket_usd, built.view_pct) == (SAMPLE.bucket_usd, SAMPLE.view_pct)


def test_every_spot_venue_names_its_own_walls() -> None:
    labels = {i.label for i in SAMPLE.upcoming if i.cat == "orderbook"}
    assert labels == {"币安现货卖墙", "币安现货买墙", "Coinbase 现货卖墙", "Coinbase 现货买墙"}
