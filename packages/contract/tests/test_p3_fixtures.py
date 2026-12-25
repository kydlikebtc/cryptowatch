"""P3 样例夹具：防漂移、地址脱敏、跨块数值自洽、体积。"""

import json
import re
from collections import defaultdict
from pathlib import Path

import pytest

from contract import (
    FULL_ADDRESS_PATTERN,
    MAX_LAYER_CELLS,
    PANORAMA_VIEWS,
    CexPositionsBlock,
    HlPositionsBlock,
    LadderBlock,
    LiqEstBlock,
    PanoramaBlock,
    SentinelsBlock,
    canonical_json,
    content_hash,
    parse_envelope,
)
from contract.samples import P3_BLOCKS, build_p3_envelopes, build_terminal_envelopes
from contract.samples.chain_ladder_sample import usd_amount
from contract.samples.data import GENERATED_MS

MAX_PANORAMA_BYTES = 600_000
ENVELOPES = {e.block: e for e in build_p3_envelopes()}
HL: HlPositionsBlock = ENVELOPES["hl_positions"].payload
CEX: CexPositionsBlock = ENVELOPES["cex_positions"].payload
LIQ: LiqEstBlock = ENVELOPES["liq_est"].payload
PANO: PanoramaBlock = ENVELOPES["panorama"].payload
LADDER: LadderBlock = ENVELOPES["chain_ladder"].payload
SENTINELS: SentinelsBlock = ENVELOPES["chain_sentinels"].payload
MARKET = build_terminal_envelopes()[0].payload


def _raw(fixtures_dir: Path, block: str) -> str:
    return (fixtures_dir / f"{block}.envelope.json").read_text(encoding="utf-8")


@pytest.mark.parametrize("block", P3_BLOCKS)
def test_fixtures_match_generator_output(fixtures_dir: Path, block: str) -> None:
    raw = _raw(fixtures_dir, block)
    assert parse_envelope(block, raw) == ENVELOPES[block], (
        "夹具过期，请运行 python -m contract.samples"
    )
    data = json.loads(raw)
    assert data["content_hash"] == content_hash(data["payload"])
    assert data["generated_ms"] == GENERATED_MS


@pytest.mark.parametrize("block", P3_BLOCKS)
def test_no_full_address_anywhere(fixtures_dir: Path, block: str) -> None:
    raw = _raw(fixtures_dir, block)
    assert not FULL_ADDRESS_PATTERN.search(raw)
    without_hash = raw.replace(json.loads(raw)["content_hash"], "")
    assert not re.search(r"[0-9a-fA-F]{40}", without_hash)


# ---------- hl_positions ----------


def test_hl_totals_agree() -> None:
    assert HL.price is not None
    assert HL.coverage.pct == pytest.approx(
        (HL.coverage.tracked_usd_m or 0) / (HL.coverage.oi_usd_m or 1) * 100, abs=0.01
    )
    assert HL.quadrants is not None
    ntl = sum(q.ntl_usd_m for q in HL.quadrants)
    assert ntl == pytest.approx(HL.coverage.tracked_usd_m, abs=0.01)
    assert sum(q.n for q in HL.quadrants) == HL.coverage.tracked_n
    assert sum(q.share_pct or 0 for q in HL.quadrants) == pytest.approx(100, abs=0.05)
    assert HL.net_upnl_pct == pytest.approx(
        sum(q.upnl_usd_m for q in HL.quadrants) / ntl * 100, abs=0.001
    )
    for quadrant in HL.quadrants:
        assert (quadrant.upnl_usd_m > 0) == quadrant.id.endswith("profit")


def test_hl_oi_matches_derivatives_sample() -> None:
    derivatives = build_terminal_envelopes()[1].payload
    row = next(r for r in derivatives.oi if r.venue == "hyperliquid")
    assert (HL.coverage.oi_usd_m or 0) * 1e6 / (HL.price or 1) == pytest.approx(row.oi_btc, abs=0.1)


def test_hl_liq_map_and_magnet() -> None:
    assert HL.liq_map is not None
    assert HL.price is not None
    for row in HL.liq_map.bins:
        assert row.long_usd_m == 0 or row.px < HL.price
        assert row.short_usd_m == 0 or row.px > HL.price
        assert row.px % HL.liq_map.bin_usd == 0
    magnet = HL.liq_map.magnet
    assert magnet is not None
    assert magnet.label == "up"
    assert magnet.bias == pytest.approx(
        (magnet.up_w_m - magnet.dn_w_m) / (magnet.up_w_m + magnet.dn_w_m), abs=1e-4
    )


def test_hl_cost_bands_cover_all_states_used_by_ui() -> None:
    assert HL.cost_bands is not None
    states = [b.state_code for b in HL.cost_bands]
    assert states.count("at_price") == 1
    assert {"mixed", "long_profit_below", "short_trapped_below", "short_profit_above"} <= set(
        states
    )
    assert any(b.cohort_remain_pct is None for b in HL.cost_bands)


def test_hl_events_story_is_consistent() -> None:
    assert {e.action for e in HL.smart_events} == {"open", "add", "reduce", "close", "flip"}
    assert any(not e.confirmed and e.leverage is None for e in HL.smart_events)
    for event in HL.smart_events:
        assert event.tag is not None or event.is_whale
        assert event.delta_usd_m == pytest.approx(event.delta_btc * event.price / 1e6, abs=0.001)
        assert all(m.ts_ms < event.ts_ms for m in event.recent)
    by_addr = {(e.addr_id, e.ts_ms): e for e in HL.smart_events}
    for event in HL.smart_events:
        for move in event.recent:
            earlier = by_addr.get((event.addr_id, move.ts_ms))
            assert earlier is None or (earlier.action, earlier.delta_btc) == (
                move.action, move.delta_btc,
            )  # fmt: skip
    for liq in HL.liq_events:
        assert liq.damage_pct == pytest.approx(
            abs(liq.closed_pnl_usd or 0) / (liq.prev_account_value_usd or 1) * 100, abs=0.01
        )


# ---------- cex_positions / liq_est ----------


def test_cex_block_is_consistent() -> None:
    assert CEX.price == MARKET.price
    assert {b.state for b in CEX.batches} == {"ok", "warming"}
    items = [i for b in CEX.batches for i in b.items]
    assert len({i.id for i in items}) == len(items)
    assert {i.side for i in items} == {"long", "short", "unknown"}
    assert any(i.hl_resonance for i in items)
    assert any(i.cross_venue for i in items)
    for item in items:
        assert item.first_ms % 3_600_000 == item.status_since_ms % 3_600_000 == 0
        assert item.range_lo <= item.cost_lo
        assert item.cost_hi <= item.range_hi
    for derived in CEX.tilt.derived:
        rows = {r.kind: r for r in CEX.tilt.rows if r.venue == derived.venue}
        share = (rows["top_position"].long_share_pct or 0) / 100
        assert derived.net_long_index == pytest.approx(2 * share - 1, abs=1e-4)


def test_liq_est_is_uncalibrated_and_sided() -> None:
    assert LIQ.calibration.status == "uncalibrated"
    assert LIQ.price is not None
    for profile in LIQ.profiles:
        assert sum(w.w for w in profile.leverage) == pytest.approx(1.0)
        assert max(max(b.long_rel, b.short_rel) for b in profile.bins) == 100.0
        for band in profile.bands:
            assert (band.px_hi < LIQ.price) == (band.side == "long")
    resonant = [b for p in LIQ.profiles for b in p.bands if b.resonance]
    assert len(resonant) == 4, "两处共振，两档各一条"


# ---------- panorama ----------


def test_panorama_size_and_layers() -> None:
    raw = json.dumps(json.loads(canonical_json(PANO)), separators=(",", ":"))
    assert len(raw.encode()) <= MAX_PANORAMA_BYTES
    by_id = {v.id: v for v in PANO.views}
    assert tuple(by_id) == PANORAMA_VIEWS
    assert by_id["1h"].quad is None
    assert set(by_id["1h"].lanes.oi_btc) == {None}
    for view in PANO.views:
        assert view.start_ms + view.cols * view.col_ms == GENERATED_MS
        assert len(view.candles) == view.cols
        assert view.candles[-1][4] == MARKET.price
        for layer in (view.net, view.quad, view.hl, view.big):
            assert layer is None or 0 < len(layer.cells) <= MAX_LAYER_CELLS


def test_panorama_net_columns_equal_cvd_lane() -> None:
    for view in PANO.views:
        assert view.net is not None
        totals: dict[int, float] = defaultdict(float)
        for col, _, net in view.net.cells:
            totals[col] += net
        for col, cvd in enumerate(view.lanes.cvd_btc):
            assert totals[col] == pytest.approx(cvd, abs=0.02 + abs(cvd or 0) * 2e-3)


def test_panorama_views_agree_with_each_other() -> None:
    by_id = {v.id: v for v in PANO.views}
    fine, coarse = by_id["4h"], by_id["72h"]
    recent = coarse.candles[-4:]
    assert max(c[2] for c in fine.candles) == max(c[2] for c in recent)
    assert min(c[3] for c in fine.candles) == min(c[3] for c in recent)
    assert fine.lanes.oi_btc[-1] == coarse.lanes.oi_btc[-1]


# ---------- chain_ladder / chain_sentinels ----------


def test_chain_ladder_uses_all_categories() -> None:
    ladder = build_terminal_envelopes()[4].payload
    ids = {c.id for c in LADDER.categories}
    assert not ids & {c.id for c in ladder.categories}, "类别 id 不许与 ladder 块重名"
    assert {i.cat for i in (*LADDER.upcoming, *LADDER.past)} == ids
    assert (LADDER.price, LADDER.bucket_usd, LADDER.view_pct) == (
        HL.price, ladder.bucket_usd, ladder.view_pct,
    )  # fmt: skip


def test_chain_ladder_amounts() -> None:
    for item in (*LADDER.upcoming, *LADDER.past):
        assert (item.amount_m is None) == item.cat.startswith("liq_est"), item.label
    assert HL.liq_map is not None
    bins = {b.px: b for b in HL.liq_map.bins}
    for item in LADDER.upcoming:
        if item.cat == "hl_liq":
            row = bins[item.price // HL.liq_map.bin_usd * HL.liq_map.bin_usd]
            assert item.amount_m == (row.long_usd_m or row.short_usd_m)
            assert item.side == ("resistance" if "空头" in item.label else "support")


def test_chain_sentinels_refer_to_other_blocks() -> None:
    known = {e.id for e in HL.smart_events} | {e.id for e in HL.liq_events}
    known |= {i.id for b in CEX.batches for i in b.items}
    for event in SENTINELS.events:
        assert event.dedup_key.startswith(f"{event.rule_id}:")
        assert event.cat in {"positioning", "market", "system"}
        key = event.dedup_key.removeprefix(f"{event.rule_id}:")
        if event.rule_id in {"hl_smart_move", "hl_whale_liq", "cex_batch_new"}:
            assert key in known
    assert {e.context is None for e in SENTINELS.events} == {True, False}, "上下文有与没有都要有"
    liq_est_text = [
        " ".join((e.title, *e.lines, *(v for _, v in e.kv)))
        for e in SENTINELS.events
        if e.rule_id == "liq_est_sweep"
    ]
    assert liq_est_text
    assert all("模型" in text for text in liq_est_text)


def test_usd_amount_units() -> None:
    assert usd_amount(12.36) == "$12.4M"
    assert usd_amount(1_325.0) == "$1.32B"
