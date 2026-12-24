"""评分任务测试的造数工具：直接往库里放面板行，外加一份「回测定权版」的规则文件。"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, cast

import pytest
from sqlalchemy import delete

from contract import ScoreBlock
from market.config import Settings
from market.p4.api import NOTHING, CycleCtx, P4Deps
from market.p4.models import FactorValueRow, p4_table
from market.p4.panel_job import load_factors
from market.p4.reader import MarketReader, ReaderParams
from market.p4.scorer_job import ScorerJob, build_job
from market.p4.storage import P4Store, ScoreRecord
from market.runtime.p2.step import StepOutput
from market.storage.repo import MarketRepo
from quant.factors.spec import FactorSet, FactorSpec, FactorValue, load_factor_set
from quant.rules import read_rules
from quant.scorer.model import load_scorer
from quant.series import OFFICIAL_STEP_MS, is_official

from .helpers import DAY, HOUR, MIN, SYMBOL, T0

PARAMS = ReaderParams(own_min_coverage=0.9, basis_step_ms=5 * MIN, stable_delay_ms=6 * HOUR)
FACTORS = load_factor_set()
"""线上评分绑定的因子集。"""
PANEL = load_factors(None)
"""面板算的因子集：含有上面那一套的全部因子。"""
LIVE = load_scorer("scorer_v0_1", FACTORS)
SETTLE = 2 * MIN
EIGHT, NINE, NOON = T0 + 8 * HOUR, T0 + 9 * HOUR, T0 + 12 * HOUR
TRAINED = "scorer_v9_0"
RULE_FILES = (
    "factors_v1.json", "factors_v2.json", "scorer_v0_1.json", "evidence_v1.json",
    "outcomes_v1.json",
)  # fmt: skip

type Reading = float | str | None
"""一个因子在测试行里的取值：数值 = norm，文本 = 类别，None = 缺数据。"""


def bullish(norm: float = 1.0) -> dict[str, Reading]:
    """每个计分因子都给同样强度的偏多读数。"""
    top = {"P_oi_px_quadrant": "open_long", "S_va_pos": "above"}
    return {
        item.factor: top[item.factor] if item.cat_map else item.sign * norm
        for item in LIVE.rules.weights
    }


def _value(spec: FactorSpec, reading: Reading, ts_ms: int) -> FactorValue:
    present = reading is not None
    return FactorValue(
        factor_id=spec.id, version=spec.version, ts_ms=ts_ms, official=is_official(ts_ms),
        raw=1.5 if isinstance(reading, float) else None,
        cat=reading if isinstance(reading, str) else None,
        norm=reading if isinstance(reading, float) else None, coverage=1.0 if present else None,
        baseline_n=180 if present else 0, seed_share=0.25 if present else 0.0,
        reason=None if present else "no_data", as_of_ms=ts_ms if present else None,
    )  # fmt: skip


def put_panel(
    store: P4Store, ts_ms: int, readings: Mapping[str, Reading], factors: FactorSet = PANEL
) -> None:
    """一格完整的面板；没提到的因子一律缺数据。已经落过库的格不会被它改写。"""
    values = [_value(spec, readings.get(spec.id), ts_ms) for spec in factors.factors]
    store.upsert_factor_values(values, "live")


def forget_panel(store: P4Store, ts_ms: int) -> None:
    """把一格的面板从库里抹掉；线上不会有这种事，只用来造「重算结果不同」的场面。"""
    table = p4_table(FactorValueRow)
    store._db.write("test", lambda conn: conn.execute(delete(table).where(table.c.ts_ms == ts_ms)))


def trained_rules(**changes: Any) -> dict[str, Any]:
    """回测定权版：两个因子的权重对调，带出处与留出集结果。数字是编的。"""
    base = read_rules("scorer_v0_1.json")
    swap = {"F_zspot_24h": 4, "F_zspot_4h": 10}
    weights = [{**w, "weight": swap.get(w["factor"], w["weight"])} for w in base["weights"]]
    provenance = {
        "run_id": "fit-test", "data_hash": "abc", "train_from_ms": T0 - 800 * DAY,
        "train_to_ms": T0 - 70 * DAY, "n_bars": 4_380, "n_eff": 730, "hypotheses_tested": 90,
        "holdout": {"checked": True, "ic": 0.04, "t_adj": 2.1, "n_eff": 60},
        "generated_ms": T0 - 60 * DAY,
    }  # fmt: skip
    return {
        **base, "scorer_version": TRAINED, "status": "calibrated", "weights": weights,
        "provenance": provenance, **changes,
    }  # fmt: skip


def write_rules(folder: Path, *extra: Mapping[str, Any]) -> Path:
    """一个完整的规则目录：`RULE_FILES` 加上 `extra` 里的各版评分规则。"""
    for name in RULE_FILES:
        (folder / name).write_text(json.dumps(read_rules(name)), encoding="utf-8")
    for rules in extra:
        path = folder / f"{rules['scorer_version']}.json"
        path.write_text(json.dumps(rules), encoding="utf-8")
    return folder


def logged(caplog: pytest.LogCaptureFixture, event: str) -> dict[str, Any]:
    """最近一条某事件的结构化日志附带的键值；没有这条就失败。"""
    found = [r for r in caplog.records if r.getMessage() == event]
    assert found, f"没有记 {event}"
    return dict(found[-1].ctx)  # type: ignore[attr-defined]


@dataclass
class ScorerRig:
    """一套任务 + 依赖；`run` 相当于主循环里的一轮。"""

    repo: MarketRepo
    store: P4Store
    settings: Settings
    job: ScorerJob = field(init=False)

    def __post_init__(self) -> None:
        self.restart()

    def restart(self, **changes: object) -> None:
        """重启进程（可顺带改配置）：内存状态全丢，只剩库里的。"""
        self.settings = self.settings.model_copy(update=changes)
        self.job = build_job(self.settings, self.store)

    def run(self, now_ms: int) -> ScoreBlock | None:
        """跑一轮；没出块返回 None。"""
        assert self.job.due(now_ms)
        reader = MarketReader(self.repo, self.store, SYMBOL, now_ms, PARAMS)
        deps = P4Deps(self.store, reader, None, self.settings, self.repo)
        result = self.job.run(CycleCtx(now_ms, {}, StepOutput(now_ms, 1.0)), deps)
        if result is NOTHING:
            return None
        assert set(result.extra) == {"score"}
        assert not result.patched
        block = cast(ScoreBlock, result.extra["score"])
        assert ScoreBlock.model_validate(block.model_dump(mode="json")) == block
        return block

    def stored(self, **where: Any) -> tuple[ScoreRecord, ...]:
        """库里的全部评分记录。"""
        return self.store.scores(0, 2**60, **where)

    def past(self, scores: Sequence[int | None], end_ms: int, **changes: Any) -> None:
        """在 `end_ms` 之前补几格线上记录，最后一个紧挨着 `end_ms`。"""
        first_ms = end_ms - len(scores) * OFFICIAL_STEP_MS
        records = [
            ScoreRecord(
                ts_ms=ts_ms, scorer_version="scorer_v0_1", config_hash=LIVE.config_hash,
                source="live", role="live", official=True, score=score,
                band=None if score is None else "neutral", coverage=0.9, core_coverage=0.9,
                contributions=(), created_ms=ts_ms + SETTLE,
            )
            for ts_ms, score in zip(range(first_ms, end_ms, OFFICIAL_STEP_MS), scores, strict=True)
        ]  # fmt: skip
        self.store.insert_scores([replace(record, **changes) for record in records])

    def block(self, now_ms: int) -> ScoreBlock:
        """跑一轮并取出块；这一轮没出块就失败。"""
        found = self.run(now_ms)
        assert found is not None, "这一轮应该出块"
        return found


__all__ = [
    "EIGHT", "FACTORS", "LIVE", "NINE", "NOON", "PANEL", "RULE_FILES", "SETTLE", "TRAINED",
    "Reading", "ScorerRig", "bullish", "forget_panel", "logged", "put_panel", "trained_rules",
    "write_rules",
]  # fmt: skip
