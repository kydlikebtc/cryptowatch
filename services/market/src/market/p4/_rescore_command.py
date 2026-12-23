"""用一份评分规则重算历史分数（P4 规格 5.5），注册在 `market.p4.cli`。

`python -m market.p4 rescore --rules <scorer_xxx.json> --from <时刻> --to <时刻>`

只用已经落库的因子值，写 `source="replay"` 的新行；线上记录一行不动。
"""

from __future__ import annotations

import argparse
from pathlib import Path

from common.clock import Clock
from market.config import Settings
from market.p4.panel_job import load_factors
from market.p4.scorer_job import rescore
from market.p4.storage import open_p4_store
from market.storage.repo import open_repo
from quant.rules import RulesError
from quant.scorer.model import load_scorer, scorer_filename

__all__ = ["run_rescore_command"]


def run_rescore_command(settings: Settings, clock: Clock, args: argparse.Namespace) -> None:
    """重算 `(--from, --to]` 内的正式格。

    Raises:
        RulesError: 规则文件读不到、内容有误，或文件名与里面的版本名不符。
    """
    path: Path = args.rules
    if path.name != scorer_filename(path.stem):
        raise RulesError(f"评分规则的文件名应为 <版本名>.json: {path.name}")
    factors = load_factors(settings.p4_rules_dir)
    scorer = load_scorer(path.stem, factors, rules_dir=path.parent)
    now_ms = clock.now_ms()
    repo = open_repo(settings.db_url)
    try:
        store = open_p4_store(repo, settings.symbol, now_ms)
        rescore(store, factors, scorer, (args.from_ms, args.to_ms), now_ms)
    finally:
        repo.close()
