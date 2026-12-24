"""校验与端到端脚本本身：有一步不过就不能报通过，漏跑要说出来，中断之后不留下还在跑的进程。

在临时目录里搭一个假仓库：脚本是真的，工具换成记账的替身；pytest 用真的，跑的是现场写的几条用例。
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
OK = "exit 0"
WAIT_S = 20.0


def _default_interrupt() -> None:
    """verify.sh 在后台起的测试进程忽略 INT，并传给子进程；bash 捕获不了一开始就被忽略的信号。"""
    signal.signal(signal.SIGINT, signal.SIG_DFL)


class Desk:
    """假仓库。`tool` 换掉一个工具的行为，`cases` 写一个测试文件。"""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.bin = root / ".venv" / "bin"
        self.bin.mkdir(parents=True)
        (root / "web" / "node_modules" / ".bin").mkdir(parents=True)
        shutil.copytree(
            SCRIPTS, root / "scripts", ignore=shutil.ignore_patterns("tests", "__pycache__")
        )
        for name in ("ruff", "mypy", "make", "pnpm", "uv"):
            self.tool(name, OK)
        self.tool("python", f'exec "{sys.executable}" "$@"')
        self.tool("pytest", f'exec "{sys.executable}" -m pytest --import-mode=importlib "$@"')

    def tool(self, name: str, body: str) -> None:
        path = self.bin / name
        path.write_text(f"#!/bin/bash\n{body}\n", "utf-8")
        path.chmod(0o755)

    def cases(self, package: str, body: str) -> None:
        path = self.root / "packages" / package / "tests" / f"test_{package}.py"
        path.parent.mkdir(parents=True)
        path.write_text(body, "utf-8")

    def ops_test(self, name: str, body: str) -> None:
        path = self.root / "ops" / "tests" / f"{name}.sh"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, "utf-8")

    def env(self, extra: dict[str, str]) -> dict[str, str]:
        kept = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith(("VERIFY_", "E2E_", "PYTEST_", "COV", "PHASE_"))
        }
        return {**kept, "PATH": f"{self.bin}:{os.environ['PATH']}", **extra}

    def start(self, script: str, *args: str, **env: str) -> subprocess.Popen[str]:
        return subprocess.Popen(
            ["bash", str(self.root / "scripts" / script), *args],
            env=self.env(env), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            preexec_fn=_default_interrupt,
        )  # fmt: skip

    def run(self, script: str, *args: str, **env: str) -> tuple[int, str]:
        process = self.start(script, *args, **env)
        output, _ = process.communicate(timeout=120)
        return process.returncode, output


@pytest.fixture
def desk(tmp_path: Path) -> Desk:
    return Desk(tmp_path)


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def until(condition: Callable[[], bool], what: str) -> None:
    deadline = time.monotonic() + WAIT_S
    while not condition():
        assert time.monotonic() < deadline, what
        time.sleep(0.05)


# ---------------------------------------------------------------- 哪一步不过都要变红
def test_everything_passing_is_reported_as_such(desk: Desk) -> None:
    desk.cases("a", "def test_a(): pass\n")
    desk.ops_test("test_x", OK)
    (desk.root / ".gitignore").write_text(".venv/\n", "utf-8")
    subprocess.run(["git", "init", "-q", str(desk.root)], check=True)
    code, output = desk.run("verify.sh")
    assert code == 0, output
    assert output.rstrip().endswith("校验通过")


@pytest.mark.parametrize(
    ("stage", "tool"),
    [("static", "ruff"), ("static", "mypy"), ("static", "make"), ("static", "pnpm"),
     ("web", "pnpm")],
)  # fmt: skip
def test_any_failing_tool_turns_the_run_red(desk: Desk, stage: str, tool: str) -> None:
    desk.tool(tool, "echo 坏在这里; exit 3")
    code, output = desk.run("verify.sh", stage)
    assert code == 1
    assert "坏在这里" in output
    assert "校验没有通过" in output


def test_failure_is_not_lost_with_the_log_directory(desk: Desk) -> None:
    """日志目录说好可以随时删；磁盘写满时同样什么都记不下来。结果不能靠其中的文件传递。"""
    desk.tool("mypy", f'rm -rf "{desk.root}/.verify"; exit 1')
    code, output = desk.run("verify.sh", "static")
    assert code == 1, output
    assert "校验通过" not in output


def test_failing_ops_script_turns_the_run_red_wherever_it_is(desk: Desk) -> None:
    for index in range(6):
        desk.ops_test(f"test_{index}", "exit 1" if index == 1 else OK)
    code, output = desk.run("verify.sh", "ops")
    assert code == 1
    assert output.count("  通过  ") == 5


def test_missing_dependencies_that_cannot_be_installed_turn_the_run_red(desk: Desk) -> None:
    (desk.bin / "pytest").unlink()
    desk.tool("uv", "exit 2")
    code, output = desk.run("verify.sh", "static")
    assert code == 1
    assert "install-py" in output
    assert "静态检查" not in output


@pytest.mark.parametrize(
    ("args", "env"),
    [
        (("nonsense",), {}),
        (("static", "e2e"), {}),
        (("py",), {"VERIFY_JOBS": "0"}),
        (("py",), {"VERIFY_GROUP": "2"}),
    ],
)
def test_wrong_usage_runs_nothing(desk: Desk, args: tuple[str, ...], env: dict[str, str]) -> None:
    code, output = desk.run("verify.sh", *args, **env)
    assert code == 2
    assert "==" not in output


# ---------------------------------------------------------------- 后端测试
def test_one_failing_case_is_enough_in_whichever_group(desk: Desk) -> None:
    for name in ("a", "b", "c"):
        desk.cases(name, f"def test_{name}(): assert {name == 'b'} is False\n")
    code, output = desk.run("verify.sh", "py", VERIFY_JOBS="3")
    assert code == 1
    assert "共 3 条：通过 2，失败 1" in output
    codes = [desk.run("verify.sh", "py", VERIFY_GROUP=f"{i}/3")[0] for i in (1, 2, 3)]
    assert sorted(codes) == [0, 0, 1]


def test_group_out_of_range_is_not_a_quiet_pass(desk: Desk) -> None:
    desk.cases("a", "def test_a(): pass\n")
    assert desk.run("verify.sh", "py", VERIFY_GROUP="3/2")[0] == 1


def test_cases_nobody_ran_are_reported(desk: Desk) -> None:
    """目录不叫 tests 的文件分组时找不到，pytest 却收得到：必须当场说出来。"""
    desk.cases("a", "def test_a(): pass\n")
    (desk.root / "packages" / "a" / "test_stray.py").write_text("def test_s(): pass\n", "utf-8")
    code, output = desk.run("verify.sh", "py")
    assert code == 1
    assert "漏跑 1" in output


def test_a_group_that_dies_halfway_is_red(desk: Desk) -> None:
    desk.cases("a", "import os\ndef test_a(): os._exit(0)\ndef test_b(): pass\n")
    code, output = desk.run("verify.sh", "py")
    assert code == 1
    assert "漏跑 1" in output


# ---------------------------------------------------------------- 中断
@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGINT])
@pytest.mark.parametrize(
    ("script", "args", "tool"),
    [
        ("verify.sh", ("static",), "mypy"),
        ("verify.sh", ("web", "ops"), "pnpm"),
        ("e2e.sh", ("1",), "pnpm"),
    ],
)
def test_interrupting_leaves_nothing_running(
    desk: Desk, script: str, args: tuple[str, ...], tool: str, signum: signal.Signals
) -> None:
    marks = desk.root / "pids"
    marks.mkdir()
    # 孙进程才是真正干活的那个（pnpm → node → 工作进程），只停直接的子进程不够。
    desk.tool(tool, f'sleep 60 & echo $! >"{marks}/$$"; wait')
    process = desk.start(script, *args, JOB_STOP_GRACE_S="1")
    until(lambda: any(p.read_text() for p in marks.iterdir()), "一步都没有开始")
    process.send_signal(signum)
    output, _ = process.communicate(timeout=WAIT_S)
    assert process.returncode == 128 + signum, output
    assert "通过\n" not in output
    pids = [int(p.read_text()) for p in marks.iterdir() if p.read_text()]
    until(lambda: not any(map(alive, pids)), "还有进程在跑")


# ---------------------------------------------------------------- 端到端
def test_e2e_is_red_when_any_group_or_the_admin_run_fails(desk: Desk) -> None:
    assert desk.run("e2e.sh", "2")[0] == 0
    for broken in ("--shard=2/2", "admin/playwright.config.ts"):
        desk.tool("pnpm", f'case "$*" in *playwright*"{broken}"*) exit 1 ;; esac')
        code, output = desk.run("e2e.sh", "2")
        assert code == 1, broken
        assert "端到端没有通过" in output


def test_e2e_failure_is_not_lost_with_the_log_directory(desk: Desk) -> None:
    desk.tool("pnpm", f'case "$*" in *playwright*) rm -rf "{desk.root}/.verify"; exit 1 ;; esac')
    assert desk.run("e2e.sh", "1")[0] == 1


def test_e2e_build_failure_stops_before_the_tests(desk: Desk) -> None:
    desk.tool("pnpm", "exit 1")
    code, output = desk.run("e2e.sh", "1")
    assert code == 1
    assert "== 端到端" not in output


def test_e2e_one_project_skips_the_admin_run(desk: Desk) -> None:
    calls = desk.root / "calls"
    desk.tool("pnpm", f'printf "%s\\n" "$*" >>"{calls}"')
    assert desk.run("e2e.sh", "1", E2E_PROJECT="webkit", E2E_SKIP_BUILD="1")[0] == 0
    (only,) = calls.read_text("utf-8").splitlines()
    assert "--project=webkit" in only
    assert desk.run("e2e.sh", "x")[0] == 2
