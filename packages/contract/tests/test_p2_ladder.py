"""ladder-1.1 起：P2 条目由 range / pivots / sentinels 样例推得；past 条目的约束；兼容 1.0 载荷。"""

import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel, ValidationError

from contract import (
    DEFAULT_VIEW_PCT,
    ContentHashMismatchError,
    EnvelopeValidationError,
    LadderBlock,
    content_hash,
    parse_envelope,
)
from contract.samples import (
    build_ladder_block,
    build_pivots_block,
    build_range_block,
    build_sentinels_block,
)
from contract.samples.data import GENERATED_MS
from contract.samples.sentinels_data import HOUR_MS
from contract.samples.structure_data import PAST_MAX_AGE_H


def _dump(model: BaseModel) -> dict[str, Any]:
    data: dict[str, Any] = model.model_dump(mode="json", by_alias=True)
    return data


def test_ladder_p2_items_come_from_the_p2_samples() -> None:
    ladder, block, pivots = build_ladder_block(), build_range_block(), build_pivots_block()
    assert ladder.view_pct == DEFAULT_VIEW_PCT == 15
    box, brk = block.range_4h, block.range_1h.breakout
    assert brk is not None
    assert box.high is not None
    assert box.low is not None
    assert box.width_usd is not None
    ranged = {i.label: i.price for i in ladder.upcoming if i.cat == "range"}
    assert ranged["4H 上沿"] == box.high
    assert ranged["4H 下沿"] == box.low
    assert (ranged["4H 箱内 VAH"], ranged["4H 箱内 POC"], ranged["4H 箱内 VAL"]) == (
        box.vah, box.poc, box.val,
    )  # fmt: skip
    assert ranged["4H 向上破位确认位"] == box.high + 0.25 * box.width_usd
    assert ranged["4H 向下破位确认位"] == box.low - 0.25 * box.width_usd
    assert ranged["4H 上破 TP1"] == box.high + 0.75 * box.width_usd
    assert ranged["4H 下破 TP2"] == box.low - 1.15 * box.width_usd
    assert (ranged["1H 上破 TP1"], ranged["1H 上破 TP2"]) == (brk.tp1, brk.tp2)
    assert all(i.time_ms is None and i.dir is None for i in ladder.upcoming)

    past = ladder.past
    assert {i.cat for i in past} == {"div_trap", "pivot", "breakout"}
    assert [(-i.price, -(i.time_ms or 0)) for i in past] == sorted(
        (-i.price, -(i.time_ms or 0)) for i in past
    )
    broke = [i for i in past if i.cat == "breakout"]
    assert [(i.price, i.time_ms, i.dir) for i in broke] == [(brk.brk_px, brk.brk_ms, brk.dir)]
    oldest = GENERATED_MS - int(PAST_MAX_AGE_H * HOUR_MS)
    confirmed = {
        p.price: p for level in pivots.levels for p in level.confirmed if p.confirmed_ms >= oldest
    }
    pivot_items = [i for i in past if i.cat == "pivot"]
    assert sorted(i.price for i in pivot_items) == sorted(confirmed)
    for item in pivot_items:
        assert item.dir == (-1 if confirmed[item.price].kind == "high" else 1)
    assert next(i for i in pivot_items if i.price == 84_300).label == "大级别低点"
    assert 108_400 not in confirmed, "大级别高点已超过最远列出时长，不再列"
    events = {e.rule_id: e for e in build_sentinels_block().events}
    div, trap = (i for i in past if i.cat == "div_trap")
    assert div.time_ms == events["cvd_divergence"].ts_ms
    assert dict(events["cvd_divergence"].kv)["新极值"] == f"{div.price:,.0f}"
    assert trap.time_ms == events["new_trap"].ts_ms, "时刻是识别出成本区的那一刻，不是状态变化"
    assert dict(trap.kv)["成本区"] == dict(events["trap_state"].kv)["成本区"]


def test_ladder_past_items_need_time_and_dir() -> None:
    block = _dump(build_ladder_block())
    missing = {**block["past"][0], "time_ms": None}
    with pytest.raises(ValidationError, match="time_ms"):
        LadderBlock.model_validate({**block, "past": [missing]})
    wrong_side = {**block["past"][0], "cat": "range"}
    with pytest.raises(ValidationError, match="range"):
        LadderBlock.model_validate({**block, "past": [wrong_side]})


def test_ladder_1_0_payload_still_validates(fixtures_dir: Path) -> None:
    """向后兼容：P1 时期的 ladder-1.0 夹具原样通过现行模型，缺的键取默认值。"""
    raw = json.loads(
        (fixtures_dir / "legacy" / "ladder-1.0.envelope.json").read_text(encoding="utf-8")
    )
    assert raw["schema_version"] == "ladder-1.0"
    assert "view_pct" not in raw["payload"]
    block = LadderBlock.model_validate(raw["payload"])
    assert block.view_pct == DEFAULT_VIEW_PCT
    assert block.past == ()
    assert all(i.time_ms is None and i.dir is None for i in block.upcoming)
    dumped = _dump(block)
    assert dumped.pop("view_pct") == DEFAULT_VIEW_PCT
    assert dumped.pop("rule_version") is None
    for item in dumped["upcoming"]:
        assert (item.pop("time_ms"), item.pop("dir")) == (None, None)
    assert dumped == raw["payload"], "去掉后来新增的键后与 1.0 payload 完全一致"
    assert content_hash(dumped) == raw["content_hash"]
    current = build_ladder_block()
    p1_cats = {"structure", "naked_poc", "options"}
    assert [i.price for i in current.upcoming if i.cat in p1_cats] == [
        i.price for i in block.upcoming if i.cat in p1_cats
    ], "P1 类别的条目没有变（墙除外：现行样例列全部现货场所，1.0 时期只列第一家）"


def test_ladder_1_0_envelope_is_refused_at_the_envelope_layer(fixtures_dir: Path) -> None:
    """兼容边界（评审 U-1）：1.0 只在 payload 模型这一层兼容，**信封层不兼容**。

    `parse_envelope` 严格核对 `schema_version`，并按补了默认值的模型重算哈希，所以 1.0 信封进不了
    中继：中继与计算节点必须同时升级，P1 留在磁盘上的 ladder.json 会被丢弃、等下一轮推送。
    这条用例把这个边界钉住——哪天要放宽，得连同 README 的升级步骤一起改。
    """
    raw = json.loads(
        (fixtures_dir / "legacy" / "ladder-1.0.envelope.json").read_text(encoding="utf-8")
    )
    with pytest.raises(EnvelopeValidationError, match=r"schema_version.*ladder-1\.2.*ladder-1\.0"):
        parse_envelope("ladder", raw)
    relabelled = {**raw, "schema_version": "ladder-1.2"}  # 只改版本号也不行：哈希按补全后的内容算
    with pytest.raises(ContentHashMismatchError):
        parse_envelope("ladder", relabelled)
