"""离线重打分：同一份规则逐值相同，换规则按阶段对比，样本不足不给胜率。"""

from __future__ import annotations

import dataclasses
import json
import sqlite3
from collections.abc import Iterator, Mapping, Sequence
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from common.clock import FixedClock
from contract import SqueezeRules
from squeeze import rescore as mod
from squeeze.attribution import BackfillConfig
from squeeze.candidate import Facts, score_facts
from squeeze.inputs import encode_inputs
from squeeze.rescore import RECORDED, StageSummary, pacing, rescore
from squeeze.rescore_text import render
from squeeze.scan import run_scan
from squeeze.storage import RoundPrices, ScoreInputs, SqueezeRepo, create_db_engine
from squeeze.testing import make_scenario

NOW = 1_800_000_000_000
HOUR_MS = 3_600_000
CFG = BackfillConfig(give_up_h=48.0, max_signals=100)


@pytest.fixture
def db(tmp_path: Path) -> Path:
    return tmp_path / "r.db"


@pytest.fixture
def repo(db: Path) -> Iterator[SqueezeRepo]:
    repo = SqueezeRepo(create_db_engine(f"sqlite:///{db}"))
    yield repo
    repo.close()


def _fact(sym: str, *, chg: float = 0.0, price: float = 1.0, **extra: Any) -> Facts:
    """除涨跌外都平庸的一个合约：涨幅够大是主升暴拉，否则是观望。"""
    base = Facts(
        exchange="binance",
        sym=sym,
        inst_id=f"{sym}USDT",
        price=price,
        chg_24h_pct=chg,
        vol_24h_m=50.0,
        has_spot=True,
        spot_known=True,
        fr_int_h=8,
        top_ls=1.0,
        glb_ls=1.0,
        taker_bs=1.0,
        chg_4h_pct=0.0,
        oi_m=1.0,
        oi_vol_ratio=0.01,
        doi_24h_pct=0.0,
        doi_48h_pct=0.0,
        funding_pct=0.01,
        basis_pct=0.0,
        ls_div=0.0,
        dd_7d_pct=0.0,
        max_3d_30d_pct=0.0,
    )
    return dataclasses.replace(base, **extra)


def _keep(
    repo: SqueezeRepo,
    rules: SqueezeRules,
    hour: int,
    facts: Sequence[Facts],
    prices: Mapping[str, float] | None = None,
) -> None:
    at_ms = NOW + hour * HOUR_MS
    cands = [score_facts(f, rules, updated_ms=at_ms) for f in facts]
    payload = encode_inputs(facts, cands)
    repo.archive.save_inputs(ScoreInputs("binance", at_ms, rules.rule_version, len(facts), payload))
    table = {f.inst_id: f.price for f in facts} | dict(prices or {})
    repo.archive.save_prices(RoundPrices("binance", at_ms, table, tuple(f.inst_id for f in facts)))


def _stage(stages: Sequence[StageSummary], code: str) -> StageSummary:
    return next(s for s in stages if s.stage == code)


def _stricter(rules: SqueezeRules, version: str = "v9") -> SqueezeRules:
    """主升暴拉的门槛提到 80%。"""
    thresholds = rules.stage_thresholds.model_copy(update={"pumping_chg_24h_gte": 80.0})
    return rules.model_copy(update={"rule_version": version, "stage_thresholds": thresholds})


# ---------------------------------------------------------------- 与线上逐值相同


async def test_same_rules_reproduce_the_online_result(
    repo: SqueezeRepo, rules: SqueezeRules
) -> None:
    for i in range(3):
        at_ms = NOW + i * HOUR_MS
        await run_scan(
            list(make_scenario(at_ms)),
            repo,
            rules,
            FixedClock(at_ms),
            CFG,
            inputs_interval_s=3600,
        )
    report = rescore(repo.archive, rules)
    assert (report.rounds, report.contracts, report.broken) == (3, 12, 0)
    assert (report.score_changed, report.stage_changed) == (0, 0)
    assert (report.candidate.checked, report.candidate.mismatched) == (12, 0)
    assert report.baseline.label == RECORDED
    assert report.consistent
    assert "逐值相同" in render(report)


def test_silent_rule_change_is_caught(repo: SqueezeRepo, rules: SqueezeRules) -> None:
    """改了规则没换版本号：核对失败，并指出是哪一个合约。"""
    _keep(repo, rules, 0, [_fact("PUMP", chg=50.0), _fact("CALM")])
    report = rescore(repo.archive, _stricter(rules, rules.rule_version))
    assert (report.candidate.checked, report.candidate.mismatched) == (2, 1)
    assert not report.consistent
    assert "PUMPUSDT" in report.candidate.examples[0]
    assert "核对失败" in render(report)


# ---------------------------------------------------------------- 对比两版


def test_stage_changes_between_two_rules(repo: SqueezeRepo, rules: SqueezeRules) -> None:
    facts = [_fact("PUMP", chg=50.0), _fact("MOON", chg=90.0), _fact("CALM")]
    _keep(repo, rules, 0, facts)
    report = rescore(repo.archive, _stricter(rules), rules)
    assert report.transitions == {"PUMPING→WATCH": 1}
    assert (report.contracts, report.stage_changed, report.score_changed) == (3, 1, 0)
    assert (report.baseline.checked, report.candidate.checked) == (3, 0)  # 新版没有线上结果可核对
    assert _stage(report.baseline.stages, "PUMPING").seen == 2
    assert _stage(report.candidate.stages, "PUMPING").seen == 1


def _pump_history(repo: SqueezeRepo, rules: SqueezeRules, count: int) -> None:
    """第 1 小时 `count` 个币同时进入主升；四小时后它们涨 10%，其余不动，BTC 涨 1%。"""
    pumps = [f"P{i}" for i in range(count)]
    calm = [_fact(f"C{i}") for i in range(count)]
    for hour in range(6):
        hot = 50.0 if hour >= 1 else 0.0
        price = 1.1 if hour >= 5 else 1.0
        facts = [*(_fact(p, chg=hot, price=price) for p in pumps), *calm]
        _keep(repo, rules, hour, facts, {"BTCUSDT": 101.0 if hour >= 5 else 100.0})


def test_forward_returns_and_benchmarks(repo: SqueezeRepo, rules: SqueezeRules) -> None:
    _pump_history(repo, rules, 30)
    report = rescore(repo.archive, _stricter(rules), rules)
    pumping = _stage(report.baseline.stages, "PUMPING")
    assert (pumping.seen, pumping.entries) == (150, 30)  # 停留五小时只算进入一次
    four, day = pumping.windows[0], pumping.windows[1]
    assert (four.window_h, four.filled) == (4, 30)
    assert four.figures is not None
    assert four.figures["win_rate_pct"] == 100.0
    assert four.figures["avg_ret_pct"] == pytest.approx(10.0)
    assert (four.edge.n, four.edge.vs_btc_pct, four.edge.vs_peers_pct) == (30, 9.0, 5.0)
    assert (day.filled, day.figures) == (0, None)  # 还没到期
    assert _stage(report.candidate.stages, "PUMPING").entries == 0
    text = render(report)
    assert "胜率 100.0%" in text
    assert "比 BTC +9.00" in text


def test_small_samples_never_show_a_win_rate(repo: SqueezeRepo, rules: SqueezeRules) -> None:
    _pump_history(repo, rules, 29)
    report = rescore(repo.archive, rules)
    four = _stage(report.candidate.stages, "PUMPING").windows[0]
    assert (four.filled, four.figures, four.edge.vs_btc_pct) == (29, None, None)
    assert "胜率 " not in render(report)
    assert "样本不足 30" in render(report)


def test_first_sight_is_not_an_entry(repo: SqueezeRepo, rules: SqueezeRules) -> None:
    """留存开始时已经在阶段里的，不知道何时进入，不算。"""
    for hour in range(3):
        _keep(repo, rules, hour, [_fact("PUMP", chg=50.0)])
    assert _stage(rescore(repo.archive, rules).candidate.stages, "PUMPING").entries == 0


def test_cooldown_applies_to_repeated_entries(repo: SqueezeRepo, rules: SqueezeRules) -> None:
    """来回进出同一阶段：冷却期（6 小时）内只算一次，恰好满 6 小时那次再算，与线上一致。"""
    for hour, chg in enumerate((0.0, 50.0, 0.0, 50.0, 0.0, 0.0, 0.0, 50.0)):
        _keep(repo, rules, hour, [_fact("SWING", chg=chg)])
    assert rules.signals.cooldown_h == 6.0
    pumping = _stage(rescore(repo.archive, rules).candidate.stages, "PUMPING")
    assert (pumping.seen, pumping.entries) == (3, 2)


def test_drop_from_missing_inputs_is_not_leaving(repo: SqueezeRepo, rules: SqueezeRules) -> None:
    hot = {"doi_24h_pct": 60.0, "doi_48h_pct": 90.0, "oi_vol_ratio": 1.0, "oi_m": 15.0}
    strong = _fact("S", has_spot=False, fr_int_h=1, funding_pct=-0.5, basis_pct=-1.0, **hot)
    blind = dataclasses.replace(
        strong, doi_24h_pct=None, doi_48h_pct=None, oi_vol_ratio=None, funding_pct=None
    )
    # 冷却期设为 0：否则重复的进入会被冷却期压掉，看不出是哪一条规则在起作用
    eager = rules.model_copy(
        update={"signals": rules.signals.model_copy(update={"cooldown_h": 0.0})}
    )
    for hour, fact in enumerate((_fact("S"), strong, blind, strong)):
        _keep(repo, eager, hour, [fact])
    stages = {s.stage: s for s in rescore(repo.archive, eager).candidate.stages}
    assert (stages["STEALTH"].seen, stages["WATCH"].seen) == (2, 2)
    assert stages["STEALTH"].entries == 1


# ---------------------------------------------------------------- 边界


def test_empty_archive(repo: SqueezeRepo, rules: SqueezeRules) -> None:
    report = rescore(repo.archive, rules)
    assert (report.rounds, report.first_ms, report.consistent) == (0, None, True)
    assert "没有留存" in render(report)


def test_broken_rows_are_counted_and_skipped(
    repo: SqueezeRepo, rules: SqueezeRules, db: Path
) -> None:
    _pump_history(repo, rules, 1)
    with closing(sqlite3.connect(db)) as raw, raw:
        raw.execute("UPDATE score_inputs SET payload = x'00' WHERE at_ms = ?", (NOW + HOUR_MS,))
        raw.execute("UPDATE round_prices SET payload = x'00'")
    report = rescore(repo.archive, rules)
    assert (report.rounds, report.broken) == (5, 1)
    pumping = _stage(report.candidate.stages, "PUMPING")
    assert (pumping.entries, pumping.windows[0].filled) == (1, 0)  # 价格也坏了：没有结果


def test_only_recent_rounds(repo: SqueezeRepo, rules: SqueezeRules) -> None:
    for hour in range(4):
        _keep(repo, rules, hour, [_fact("A")])
    assert rescore(repo.archive, rules, since_ms=NOW + 2 * HOUR_MS).rounds == 2


def test_pacing_follows_the_archive() -> None:
    minutes = 60_000
    hourly = pacing([NOW + i * HOUR_MS for i in range(5)], 30)
    assert (hourly.gap_min, hourly.end_tolerance_ms) == (150, 31 * minutes)
    every_round = pacing([NOW + i * 10 * minutes for i in range(5)], 30)
    assert (every_round.gap_min, every_round.end_tolerance_ms) == (30, 15 * minutes)
    assert pacing([], 30).gap_min == pacing([NOW, NOW], 30).gap_min == 30


# ---------------------------------------------------------------- 命令行


def _rule_file(path: Path, rules: SqueezeRules) -> str:
    path.write_text(rules.model_dump_json(), encoding="utf-8")
    return str(path)


def test_command_line(
    repo: SqueezeRepo,
    rules: SqueezeRules,
    db: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _keep(repo, rules, 0, [_fact("PUMP", chg=50.0)])
    url = ["--db", f"sqlite:///{db}"]
    assert mod.main(url) == 0
    assert "逐值相同" in capsys.readouterr().out
    strict = _rule_file(tmp_path / "strict.json", _stricter(rules))
    base = _rule_file(tmp_path / "base.json", rules)
    assert mod.main([*url, "--rules", strict, "--baseline", base, "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["transitions"] == {"PUMPING→WATCH": 1}
    assert report["baseline"]["stages"][0]["windows"][0]["figures"] is None
    silent = _rule_file(tmp_path / "silent.json", _stricter(rules, rules.rule_version))
    assert mod.main([*url, "--rules", silent]) == 1
    assert "核对失败" in capsys.readouterr().out
    assert mod.main([*url, "--days", "1"]) == 0  # 留存的时刻在「将来」，照样看得到


def test_command_line_errors(tmp_path: Path) -> None:
    assert mod.main(["--db", f"sqlite:///{tmp_path / 'none.db'}"]) == 1
    assert mod.main(["--rules", str(tmp_path / "none.json")]) == 2
    for days in ("0", "-1", "nan", "inf"):
        with pytest.raises(SystemExit):
            mod.main(["--days", days])
