"""运行状态文件：跨轮记住上次成功的时刻；写不了不影响这一轮；探活脚本能读懂。"""

from __future__ import annotations

import dataclasses
import json
import logging
import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
import respx

from common.clock import FixedClock, SystemClock
from contract import SqueezeRules
from squeeze.app import App, run_cycle
from squeeze.attribution import BackfillConfig
from squeeze.config import load_settings
from squeeze.publisher import PublishConfig, Publisher
from squeeze.status import SqueezeStatus, StatusFile, write_status
from squeeze.storage import SqueezeRepo, create_db_engine
from squeeze.testing import FakeCollector, make_scenario
from squeeze.wiring import build_app

from .conftest import REPO_ROOT

NOW = 1_800_000_000_000
RELAY = "http://relay.test"
PROBE = REPO_ROOT / "ops" / "squeeze-healthcheck.py"


MOMENTS = ("cycle_ms", "collected_ms", "published_ms")


def _read(path: Path) -> dict[str, int | None]:
    """文件里的三个时刻；内存与发布次数另有用例。"""
    data = json.loads(path.read_text(encoding="utf-8"))
    return {name: data[name] for name in MOMENTS}


def test_last_success_is_remembered_across_rounds(tmp_path: Path) -> None:
    path = tmp_path / "nested" / "squeeze.status.json"  # 目录还不存在也能写
    status = StatusFile(path)
    status.record(now_ms=10, collected=False, published=False)
    assert _read(path) == {"cycle_ms": 10, "collected_ms": None, "published_ms": None}
    status.record(now_ms=20, collected=True, published=False)
    status.record(now_ms=30, collected=False, published=True)
    assert _read(path) == {"cycle_ms": 30, "collected_ms": 20, "published_ms": 30}
    assert [p.name for p in path.parent.iterdir()] == [path.name]  # 不留临时文件


def test_readers_never_see_a_half_written_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """新内容整份写好才替换上去：替换之前出事，探活读到的仍是完整的旧内容。"""
    path = tmp_path / "s.json"
    assert write_status(path, SqueezeStatus(1, 1, 1)) is True

    def fail(_src: object, _dst: object) -> None:
        raise OSError("disk trouble")

    monkeypatch.setattr(os, "replace", fail)
    assert write_status(path, SqueezeStatus(2, 2, 2)) is False
    assert _read(path) == {"cycle_ms": 1, "collected_ms": 1, "published_ms": 1}


def test_disabled_and_unwritable_files_never_fail_the_round(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    StatusFile(None).record(now_ms=1, collected=True, published=True)
    assert list(tmp_path.iterdir()) == []

    blocker = tmp_path / "file"
    blocker.write_text("x", encoding="utf-8")
    caplog.set_level(logging.WARNING)
    assert write_status(blocker / "s.json", SqueezeStatus(1, None, None)) is False
    assert [r.getMessage() for r in caplog.records] == ["status_write_failed"]


@pytest.fixture
def repo(tmp_path: Path) -> Iterator[SqueezeRepo]:
    repo = SqueezeRepo(create_db_engine(f"sqlite:///{tmp_path / 'app.db'}"))
    yield repo
    repo.close()


def _app(
    repo: SqueezeRepo,
    rules: SqueezeRules,
    client: httpx.AsyncClient,
    path: Path,
    collectors: tuple[FakeCollector, ...],
    now_ms: int = NOW,
) -> App:
    clock = FixedClock(now_ms)
    cfg = PublishConfig(base_url=RELAY, secret="status-test-secret", retries=0, backoff_s=0.0)
    return App(
        collectors=collectors,
        repo=repo,
        rules=rules,
        clock=clock,
        publisher=Publisher(client, cfg, clock),
        cadence_s=600,
        backfill=BackfillConfig(give_up_h=48.0, max_signals=10),
        status=StatusFile(path),
    )


async def test_one_working_exchange_counts_as_collected(
    repo: SqueezeRepo, rules: SqueezeRules, tmp_path: Path, respx_mock: respx.MockRouter
) -> None:
    respx_mock.post(url__startswith=RELAY).mock(return_value=httpx.Response(204))
    binance, okx = make_scenario(NOW)
    broken = dataclasses.replace(binance, fail=frozenset({"fetch_universe"}))
    path = tmp_path / "s.json"
    async with httpx.AsyncClient() as client:
        await run_cycle(_app(repo, rules, client, path, (broken, okx)))
    assert _read(path) == {"cycle_ms": NOW, "collected_ms": NOW, "published_ms": NOW}


async def test_file_carries_memory_and_publish_counts(
    tmp_path: Path, respx_mock: respx.MockRouter, monkeypatch: pytest.MonkeyPatch
) -> None:
    """装配出来的服务写的状态文件里带上内存与近一小时的发布次数。"""
    respx_mock.post(url__startswith=RELAY).mock(
        side_effect=[httpx.Response(503), httpx.Response(204), httpx.Response(401)]
    )
    monkeypatch.setenv("RELAY_INGEST_SECRET", "status-test-secret")
    monkeypatch.setenv("RELAY_INGEST_URL", RELAY)
    monkeypatch.setenv("SQUEEZE_DB_URL", f"sqlite:///{tmp_path / 'app.db'}")
    monkeypatch.setenv("SQUEEZE_STATUS_PATH", str(tmp_path / "s.json"))
    monkeypatch.setenv("SQUEEZE_PUBLISH_BACKOFF_S", "0")
    async with httpx.AsyncClient() as client:
        app = build_app(load_settings(), make_scenario(NOW), client, FixedClock(NOW))
        try:
            await run_cycle(app)
        finally:
            app.repo.close()
    data = json.loads((tmp_path / "s.json").read_text(encoding="utf-8"))
    assert data["rss_mb"] > 0
    assert data["rss_peak_mb"] >= data["rss_mb"] * 0.95
    counts = [data[f"publish_{kind}_1h"] for kind in ("ok", "retry", "gave_up")]
    assert counts == [1, 1, 1]


@pytest.mark.parametrize("method", ["fetch_universe", "deep_is_empty"])
async def test_nothing_collected_and_rejected_publish_are_told_apart(
    repo: SqueezeRepo,
    rules: SqueezeRules,
    tmp_path: Path,
    respx_mock: respx.MockRouter,
    method: str,
) -> None:
    """两所都采不到时块照样能发出去；深扫一行都没回来（如被封禁）也不算采到了。"""
    respx_mock.post(url__startswith=RELAY).mock(return_value=httpx.Response(204))
    dead = tuple(
        dataclasses.replace(c, fail=frozenset({method}), deep=()) for c in make_scenario(NOW)
    )
    path = tmp_path / "s.json"
    async with httpx.AsyncClient() as client:
        await run_cycle(_app(repo, rules, client, path, dead))
        assert _read(path) == {"cycle_ms": NOW, "collected_ms": None, "published_ms": NOW}

        respx_mock.post(url__startswith=RELAY).mock(return_value=httpx.Response(401))
        await run_cycle(_app(repo, rules, client, path, make_scenario(NOW)))
        assert _read(path) == {"cycle_ms": NOW, "collected_ms": NOW, "published_ms": None}


def _probe(path: Path) -> int:
    env = {
        "PATH": os.environ.get("PATH", ""),
        "SQUEEZE_HEALTH_STATUS_PATH": str(path),
        "SQUEEZE_HEALTH_MAX_AGE_S": "1800",
    }
    return subprocess.run(  # noqa: S603 固定的本地脚本
        [sys.executable, str(PROBE)], env=env, capture_output=True, timeout=30, check=False
    ).returncode


def test_the_container_probe_understands_the_file(tmp_path: Path) -> None:
    now_ms, path = SystemClock().now_ms(), tmp_path / "s.json"
    StatusFile(path).record(now_ms=now_ms, collected=True, published=True)
    assert _probe(path) == 0
    StatusFile(path).record(now_ms=now_ms, collected=True, published=False)
    assert _probe(path) == 1
    StatusFile(path).record(now_ms=now_ms - 1_801_000, collected=True, published=True)
    assert _probe(path) == 1
