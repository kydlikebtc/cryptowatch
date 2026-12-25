"""改过名的合约：现货判断、两所配对、旧记录都要认成同一个币。"""

from __future__ import annotations

import dataclasses
import re
from collections.abc import Iterator
from pathlib import Path

import pytest

from common.clock import FixedClock
from contract import Exchange, SqueezeRules
from squeeze.attribution import BackfillConfig
from squeeze.collectors.binance_parse import PerpFilter, parse_perp_symbols, parse_spot_bases
from squeeze.collectors.config import CollectorSettings
from squeeze.collectors.okx_parse import SwapFilter, parse_swaps
from squeeze.inputs import decode_inputs, encode_inputs
from squeeze.renames import RENAMED_SYMS, current_sym
from squeeze.scan import run_scan
from squeeze.scoring import ScoreInput, score_all
from squeeze.storage import (
    RunRecord,
    ScoreInputs,
    SignalDraft,
    SqueezeRepo,
    StageSpell,
    create_db_engine,
)
from squeeze.testing import FakeCollector, make_scenario

NOW = 1_800_000_000_000
ROUND_MS = 600_000
CFG = BackfillConfig(give_up_h=48.0, max_signals=100)
PREFIXES = CollectorSettings().sym_multiplier_prefixes
WEB_TABLE = Path(__file__).parents[3] / "web/src/features/squeeze/renamedSyms.ts"
PAIRS = [("RAYSOL", "RAY"), ("LUNA2", "LUNA"), ("DODOX", "DODO")]


@pytest.fixture
def repo(tmp_path: Path) -> Iterator[SqueezeRepo]:
    repo = SqueezeRepo(create_db_engine(f"sqlite:///{tmp_path / 'r.db'}"))
    yield repo
    repo.close()


def test_the_table() -> None:
    assert list(RENAMED_SYMS.items()) == PAIRS
    assert current_sym("BTC") == "BTC"
    # 换一次就到头：新名字不能又在表里，否则换几次结果不一样
    assert not set(RENAMED_SYMS) & set(RENAMED_SYMS.values())


def test_the_web_page_uses_the_same_table() -> None:
    """关注名单与搜索在网页里认旧代号，两张表不一致就会断开。"""
    rows = re.findall(r'\["(\w+)", "(\w+)"\]', WEB_TABLE.read_text(encoding="utf-8"))
    assert rows == PAIRS


def _perp(base: str) -> dict[str, str]:
    return {
        "symbol": f"{base}USDT",
        "baseAsset": base,
        "status": "TRADING",
        "quoteAsset": "USDT",
        "contractType": "PERPETUAL",
        "underlyingType": "COIN",
    }


@pytest.mark.parametrize(("contract", "coin"), PAIRS)
def test_a_renamed_contract_has_its_spot_and_its_peer(
    contract: str, coin: str, rules: SqueezeRules
) -> None:
    """从交易所原始响应走一遍：现货清单里有它，OKX 那边也是同一个代号。"""
    flt = PerpFilter("USDT", ("PERPETUAL",), ("COIN",), PREFIXES)
    sym = parse_perp_symbols({"symbols": [_perp(contract)]}, flt)[f"{contract}USDT"]
    spot = {"baseAsset": coin, "quoteAsset": "USDT", "status": "TRADING"}
    bases = parse_spot_bases({"symbols": [spot]}, "USDT", PREFIXES)
    assert sym in bases
    # 盘面结构不再白得「无现货」的 20 分
    assert score_all(ScoreInput(has_spot=sym in bases, fr_int_h=4), rules).factor_scores.f1 == 12

    swap = {"instId": f"{coin}-USDT-SWAP", "instFamily": f"{coin}-USDT", "state": "live"}
    swap |= {"settleCcy": "USDT", "ctType": "linear", "instCategory": "1"}
    (peer,) = parse_swaps([swap], SwapFilter("USDT", ("1",), PREFIXES)).values()
    assert peer.sym == sym


# ---------------------------------------------------------------- 升级前后不断开


def _as_ray(collector: FakeCollector, inst_id: str) -> FakeCollector:
    """把场景里的 HOT 换成 RAY；合约标识两所各用各的。"""
    (hot,) = (m for m in collector.universe if m.sym == "HOT")
    (deep,) = (d for d in collector.deep if d.inst_id == hot.inst_id)
    return dataclasses.replace(
        collector,
        universe=(dataclasses.replace(hot, sym="RAY", inst_id=inst_id),),
        deep=(dataclasses.replace(deep, inst_id=inst_id),),
    )


def _before_the_rename(repo: SqueezeRepo) -> None:
    """升级前最后一轮：信号记的是旧代号，阶段按合约记。"""
    run = RunRecord(NOW - ROUND_MS, NOW - ROUND_MS + 1, "v0.3", 1, 1, 1, 1, ())
    repo.insert_signals(
        repo.save_run(run),
        [
            SignalDraft(
                exchange="binance",
                sym="RAYSOL",
                inst_id="RAYSOLUSDT",
                stage_code="STEALTH",
                score=60,
                price=1.0,
                triggered_ms=NOW - ROUND_MS,
                snapshot_json="{}",
            )
        ],
    )
    ids: tuple[tuple[Exchange, str], ...] = (("binance", "RAYSOLUSDT"), ("okx", "RAY-USDT-SWAP"))
    repo.save_stage_spells(
        [StageSpell(e, i, "STEALTH", NOW - ROUND_MS, NOW - ROUND_MS) for e, i in ids]
    )


async def test_history_and_stage_carry_over(repo: SqueezeRepo, rules: SqueezeRules) -> None:
    _before_the_rename(repo)
    binance, okx = make_scenario(NOW)
    pair = [_as_ray(binance, "RAYSOLUSDT"), _as_ray(okx, "RAY-USDT-SWAP")]
    block = (await run_scan(pair, repo, rules, FixedClock(NOW), CFG)).squeeze

    assert [(d.sym, d.binance.inst_id, d.okx.inst_id) for d in block.dual] == [
        ("RAY", "RAYSOLUSDT", "RAY-USDT-SWAP")
    ]
    # 还在同一阶段：停留时间接着算，不多记一条信号；旧信号换成现在的代号
    assert {c.stage_entered_ms for c in block.candidates} == {NOW - ROUND_MS}
    assert [(s.sym, s.triggered_ms) for s in block.signals] == [("RAY", NOW - ROUND_MS)]


async def test_old_score_inputs_are_read_under_the_current_name(
    repo: SqueezeRepo, rules: SqueezeRules
) -> None:
    await run_scan(list(make_scenario(NOW)), repo, rules, FixedClock(NOW), CFG, inputs_interval_s=1)
    (stored, _) = repo.archive.inputs_since(0)
    facts = [r.facts for r in decode_inputs(stored)]
    old = [dataclasses.replace(f, sym="RAYSOL") if f.sym == "HOT" else f for f in facts]
    by_id = {c.inst_id: c for c in repo.load_candidates()}
    kept = [f for f in old if f.inst_id in by_id]
    payload = encode_inputs(kept, [by_id[f.inst_id] for f in kept])
    again = decode_inputs(ScoreInputs("binance", NOW, "v0.3", len(kept), payload))
    assert {r.facts.inst_id: r.facts.sym for r in again} == {"HOTUSDT": "RAY", "PUMPUSDT": "PUMP"}
