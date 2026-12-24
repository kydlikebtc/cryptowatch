"""事后表现规则：包内默认、目录覆盖、与契约对不上时启动就报错。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from chain.errors import RuleFileError
from chain.rules.outcomes import load_chain_outcome_rules
from contract import MAX_STATS_ROWS
from quant.rules import read_rules


def _override(folder: Path, **changes: object) -> Path:
    data = {**read_rules("outcomes_v1.json"), **changes}
    (folder / "outcomes_v1.json").write_text(json.dumps(data), encoding="utf-8")
    return folder


def test_defaults_are_the_shared_ones(tmp_path: Path) -> None:
    rules = load_chain_outcome_rules(None)
    assert (rules.rule_version, rules.windows_h) == ("outcomes-v1", (1, 4, 24, 72))
    assert load_chain_outcome_rules(tmp_path) == rules, "目录里没有这一份就用包内默认"


def test_a_file_in_the_rules_directory_wins(tmp_path: Path) -> None:
    folder = _override(tmp_path, rule_version="mine", give_up_h=72)
    rules = load_chain_outcome_rules(folder)
    assert (rules.rule_version, rules.give_up_h) == ("mine", 72)


@pytest.mark.parametrize(
    "changes",
    [{"min_n": 20}, {"ok_n": 90}, {"max_rows": MAX_STATS_ROWS + 1}, {"windows_h": [4, 1]}],
    ids=str,
)
def test_rules_the_contract_would_reject_fail_at_startup(
    tmp_path: Path, changes: dict[str, object]
) -> None:
    with pytest.raises(RuleFileError, match=next(iter(changes))):
        load_chain_outcome_rules(_override(tmp_path, **changes))
