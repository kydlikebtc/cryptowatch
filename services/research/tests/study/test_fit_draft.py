"""给新规则补出处、披露句与分档：样本不够时沿用预设边界并说明。"""

from __future__ import annotations

from quant.scorer.model import Holdout, Provenance, load_scorer
from research.study._fit_draft import complete_rules
from research.study._fit_rules import fit_rules
from research.study._fit_sample import FitSample
from research.study._labels import GridSample

from . import fit_world as f

BASE = load_scorer("scorer_v0_1", f.FACTORS).rules
ORIGIN = Provenance(
    run_id="fit-x", data_hash="d" * 64, train_from_ms=f.T0, train_to_ms=f.T0 + 86_400_000 * 40,
    n_bars=241, n_eff=40, hypotheses_tested=81, holdout=Holdout(checked=False),
    generated_ms=f.END,
)  # fmt: skip


def test_too_few_scored_cells_keep_the_preset_bands_and_say_so() -> None:
    rows = f.panel(f.market(days=40), days=40)
    sample = FitSample(rows, GridSample((), {}, {}), {})
    made, why = complete_rules(BASE, ORIGIN, sample, f.FACTORS, fit_rules(), None)
    assert made.bands == BASE.bands
    assert why is not None
    assert "241 格" in why
    assert "沿用预设边界" in why
    assert made.provenance == ORIGIN
    assert len(made.notes.base) == 2  # 训练区间与卫星层两句；没有「分档按分位」那一句
    assert "2022-01-01 至 2022-02-10" in made.notes.base[0]


def test_market_note_is_kept_when_history_misses_a_full_cycle() -> None:
    rows = f.panel(f.market(days=40), days=40)
    sample = FitSample(rows, GridSample((), {}, {}), {})
    made, _ = complete_rules(BASE, ORIGIN, sample, f.FACTORS, fit_rules(), "样本只有 40 天")
    assert made.notes.base[-1] == "训练区间的行情：样本只有 40 天"
