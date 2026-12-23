"""数据接入规则文件：包内默认可用；给了外部目录就只读那个目录。"""

from __future__ import annotations

import json
from importlib import resources
from pathlib import Path

import pytest

from market.p4.feeds import FEEDS_FILE, load_feeds_rules
from quant.rules import RulesError


def _packaged() -> dict[str, object]:
    raw = resources.files("market.p4").joinpath("rules", FEEDS_FILE).read_text(encoding="utf-8")
    data = json.loads(raw)
    assert isinstance(data, dict)
    return data


def test_packaged_rules_load() -> None:
    rules = load_feeds_rules()
    assert rules.rule_version == "feeds-v1"
    assert rules.reader.stable_cap_delay_h == 6  # 规格 2.1
    # 币安这组统计接口按 IP 每 5 分钟 1000 次：自己的限速要远低于它
    assert rules.lsratio.rps * 300 <= 200


def test_external_directory_replaces_the_packaged_file(tmp_path: Path) -> None:
    data = _packaged() | {"rule_version": "feeds-test"}
    (tmp_path / FEEDS_FILE).write_text(json.dumps(data), encoding="utf-8")
    assert load_feeds_rules(tmp_path).rule_version == "feeds-test"


def test_missing_or_invalid_external_file_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(RulesError, match="读不到"):
        load_feeds_rules(tmp_path)
    bad = _packaged() | {"surprise": 1}
    (tmp_path / FEEDS_FILE).write_text(json.dumps(bad), encoding="utf-8")
    with pytest.raises(RulesError, match="surprise"):
        load_feeds_rules(tmp_path)
