"""哨兵文案的数字写法、快照 / 候选事件类型的默认值与不可变性、事件排序。"""

from __future__ import annotations

import dataclasses

import pytest

from contract.samples import build_sentinel_events
from market.sentinel import texts
from market.sentinel.engine import sort_events
from market.sentinel.types import (
    CHANNEL_NAMES,
    DATA_KINDS,
    RULE_IDS,
    SERIES_PERP_1H,
    SERIES_PERP_4H,
    SERIES_PERP_15M,
    SERIES_SPOT_4H,
    Candidate,
    Snapshot,
)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (texts.fmt_usd(97_275.4), "97,275"),
        (texts.fmt_usd(1000.0), "1,000"),
        (texts.fmt_usd(0.516), "0.52"),
        (texts.fmt_usd(-12_500.0), "-12,500"),
        (texts.fmt_pct(1.837), "+1.84%"),
        (texts.fmt_pct(-0.92), "-0.92%"),
        (texts.fmt_pct(15.0, 0), "+15%"),
        (texts.fmt_mult(1.823), "1.82 倍"),
        (texts.fmt_usd_m(18_420_000.0), "$18.4M"),
        (texts.fmt_usd_m(1_234_500_000.0, 0), "$1,234M"),  # 银行家舍入：1234.5 → 1234
        (texts.fmt_hours(6.0), "6 小时"),
        (texts.fmt_hours(1.5), "1.5 小时"),
        (texts.dir_word(1), "向上"),
        (texts.dir_word(-1), "向下"),
        (texts.dir_word(0), ""),
    ],
)
def test_number_formats(text: str, expected: str) -> None:
    assert text == expected


def test_label_tables_cover_every_timeframe_and_vol_tag() -> None:
    assert set(texts.TF_LABELS) == {"15m", "1h", "4h", "1d", "1w"}
    assert set(texts.VOL_TAG_LABELS) == {"thin", "warm", "hot"}
    with pytest.raises(TypeError):
        texts.TF_LABELS["4h"] = "x"  # type: ignore[index]


def test_constants() -> None:
    assert len(RULE_IDS) == len(set(RULE_IDS)) == 15
    assert CHANNEL_NAMES == ("telegram", "feishu", "wecom")
    assert len(DATA_KINDS) == len(set(DATA_KINDS))
    series = (SERIES_PERP_15M, SERIES_PERP_1H, SERIES_PERP_4H, SERIES_SPOT_4H)
    assert len(set(series)) == 4


def test_snapshot_defaults_are_empty_and_immutable() -> None:
    snap = Snapshot(1_797_674_400_000, "BTC", None, frozenset())
    assert (snap.market, snap.derivatives, snap.options, snap.range_block, snap.pivots) == (
        None, None, None, None, None,
    )  # fmt: skip
    assert (snap.divergences, snap.traps, snap.liq, snap.expiry_stats_prev, snap.health) == (
        (), (), (), (), (),
    )  # fmt: skip
    assert dict(snap.bars) == {}
    with pytest.raises(TypeError):
        snap.bars["x"] = ()  # type: ignore[index]
    with pytest.raises(dataclasses.FrozenInstanceError):
        snap.price = 1.0  # type: ignore[misc]


def test_candidate_price_defaults_to_none() -> None:
    cand = Candidate(
        "price_spike", 1, "warn", "标题", ("一行",), (("键", "值"),), "price_spike:up:1"
    )
    assert cand.price is None
    with pytest.raises(dataclasses.FrozenInstanceError):
        cand.title = "x"  # type: ignore[misc]


def test_sort_events_newest_first_then_id() -> None:
    events = build_sentinel_events()
    twin = events[0].model_copy(update={"id": "0" * 16})
    ordered = sort_events((*reversed(events), twin))
    keys = [(-e.ts_ms, e.id) for e in ordered]
    assert keys == sorted(keys)
    assert len(ordered) == len(events) + 1
