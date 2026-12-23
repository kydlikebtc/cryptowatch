"""运行登记的细节：运行标识、代码版本、产物目录与落盘。对外入口在 `research.study.report`。"""

from __future__ import annotations

import datetime as dt
import json
import os
import subprocess  # 只跑固定参数的只读 git 命令
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Final

from common.logging import get_logger
from research.errors import ResearchError
from research.storage.runs import RunKind

__all__ = ["REPORT_FILE", "UNKNOWN_REV", "code_rev", "make_run_dir", "run_id_of", "write_report"]

_log = get_logger(__name__)
REPORT_FILE: Final = "report.json"
UNKNOWN_REV: Final = "unknown"
_GIT_TIMEOUT_S: Final = 5.0
_HASH_CHARS: Final = 8


def run_id_of(kind: RunKind, started_ms: int, data_hash: str) -> str:
    """`<kind>-<UTC 时刻，精确到毫秒>-<data_hash 前 8 位>`，也是产物目录名。"""
    moment = dt.datetime.fromtimestamp(started_ms // 1000, dt.UTC)
    stamp = f"{moment:%Y%m%dT%H%M%S}{started_ms % 1000:03d}Z"
    return f"{kind}-{stamp}-{data_hash[:_HASH_CHARS]}"


def _git(*args: str) -> str:
    command = ["git", "-C", str(Path(__file__).resolve().parent), *args]
    done = subprocess.run(  # noqa: S603 - 参数全部写死
        command, capture_output=True, text=True, check=True, timeout=_GIT_TIMEOUT_S
    )
    return done.stdout.strip()


def code_rev() -> str:
    """当前代码的 git 版本；工作区有改动时带 `-dirty`，取不到（没装 git、容器里）为 "unknown"。"""
    try:
        rev = _git("rev-parse", "--short", "HEAD")
        dirty = bool(rev) and bool(_git("status", "--porcelain"))
    except (OSError, subprocess.SubprocessError) as exc:
        _log.warning("code_rev_unknown", error=type(exc).__name__)
        return UNKNOWN_REV
    return f"{rev}-dirty" if dirty else rev or UNKNOWN_REV


def make_run_dir(runs_dir: Path, run_id: str) -> Path:
    """新建一次运行的产物目录。

    Raises:
        ResearchError: 目录已存在或建不出来。
    """
    path = runs_dir / run_id
    try:
        path.mkdir(parents=True, exist_ok=False)
    except OSError as exc:
        _log.error("run_dir_failed", run_id=run_id, error=type(exc).__name__)
        raise ResearchError(f"建不出产物目录 {path}: {exc}") from exc
    return path


def write_report(run_dir: Path, report: Mapping[str, Any]) -> Path:
    """写 `report.json`：键的顺序照给的顺序（`head` 在最前），不许含 NaN；已存在则拒绝。

    先写临时文件再改名，中途失败不会留下半份报告。

    Raises:
        ResearchError: 内容无法序列化，或写盘失败。
    """
    path = run_dir / REPORT_FILE
    draft = run_dir / f".{REPORT_FILE}.{os.getpid()}"
    try:
        text = json.dumps(report, ensure_ascii=False, indent=1, allow_nan=False)
        if path.exists():
            raise FileExistsError(f"报告已经写过: {path}")
        draft.write_text(text + "\n", encoding="utf-8")
        draft.replace(path)
    except (TypeError, ValueError, OSError) as exc:
        draft.unlink(missing_ok=True)
        _log.error("report_write_failed", path=str(path), error=type(exc).__name__)
        raise ResearchError(f"报告写不出来: {exc}") from exc
    return path
