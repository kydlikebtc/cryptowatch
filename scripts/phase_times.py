"""pytest 插件：把每条用例各阶段的耗时与结果逐行写成 JSON，供 `shard.py` 分组与核对有没有漏跑。

不用 junit 报告：它只有「准备 + 执行」的合计，模块级夹具的准备时间会全算在第一条用例头上，
看着像用例很慢。

启用：PYTHONPATH=scripts PHASE_TIMES=<输出文件> pytest -p phase_times …
没有设 PHASE_TIMES 时什么都不做。
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

__all__ = ["Recorder", "pytest_configure"]

_ENV = "PHASE_TIMES"


class Recorder:
    """每个阶段结束就追加一行：进程中途被杀，已经跑完的部分仍然看得到。"""

    def __init__(self, target: Path) -> None:
        self._target = target
        target.write_text("", "utf-8")

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        row = {
            "id": report.nodeid,
            "phase": report.when,
            "s": round(report.duration, 4),
            "outcome": report.outcome,
        }
        with self._target.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")


def pytest_configure(config: pytest.Config) -> None:
    target = os.environ.get(_ENV)
    if target:
        config.pluginmanager.register(Recorder(Path(target)))
