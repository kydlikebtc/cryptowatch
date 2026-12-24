"""分组脚本：每个文件恰好落在一组里、以准备为主的文件不拆、漏跑能被发现。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import shard
from shard import FileCost, Record

SCRIPTS = Path(__file__).resolve().parents[1]
REPO = SCRIPTS.parent


def rows(node: str, setup: float, call: float, outcome: str = "passed") -> tuple[Record, ...]:
    return (
        Record(node, "setup", setup, "passed"),
        Record(node, "call", call, outcome),
        Record(node, "teardown", 0.0, "passed"),
    )


def write(root: Path, name: str, *functions: str) -> str:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(f"def {fn}(): pass\n" for fn in functions), "utf-8")
    return name


def source(*functions: str) -> str:
    return "".join(f"def {fn}(): pass\n" for fn in functions)


# ---------------------------------------------------------------- 计价
def test_setup_is_kept_apart_from_the_call() -> None:
    cost = shard.costs_from([*rows("f.py::test_a", 5.0, 0.1), *rows("f.py::test_b", 0.0, 0.2)])
    assert cost["f.py"].fixture_s == 5.0
    assert cost["f.py"].total_s == pytest.approx(5.3)
    assert cost["f.py"].calls == {"test_a": 0.1, "test_b": 0.2}


def test_parameters_are_summed_into_their_function() -> None:
    cost = shard.costs_from(
        [*rows("f.py::T::test_a[1::2]", 0, 3), *rows("f.py::T::test_a[x]", 0, 4)]
    )
    assert cost["f.py"].calls == {"T::test_a": 7.0}


def test_a_case_that_never_ran_has_no_call_time() -> None:
    cost = shard.costs_from([Record("f.py::test_a", "setup", 0.5, "skipped")])
    assert cost == {"f.py": FileCost(0.5, 0.5, {})}


# ---------------------------------------------------------------- 拆不拆
def test_files_dominated_by_setup_are_not_split() -> None:
    cost = FileCost(60.0, 60.0, {"test_a": 30.0, "test_b": 5.0})
    assert shard.split_file("f.py", cost, source("test_a", "test_b"), 4) == (
        shard.Item(95.0, ("f.py",)),
    )


def test_slow_cases_are_split_out_and_pay_for_the_fixture_again() -> None:
    cost = FileCost(2.0, 2.0, {"test_a": 20.0, "test_b": 10.0, "test_c": 1.0})
    items = shard.split_file("f.py", cost, source("test_a", "test_b", "test_c"), 4)
    assert [(item.cost_s, item.args) for item in items] == [
        (22.0, ("f.py::test_a",)),
        (12.0, ("f.py::test_b",)),
        (3.0, ("f.py", "--deselect=f.py::test_a", "--deselect=f.py::test_b")),
    ]


@pytest.mark.parametrize(
    ("functions", "why"),
    [
        (("test_a", "test_ab", "test_c"), "按前缀去掉 test_a 会连 test_ab 一起去掉"),
        (("test_c",), "缓存里的用例已经改名或删掉"),
    ],
)
def test_cases_that_cannot_be_deselected_exactly_stay(functions: tuple[str, ...], why: str) -> None:
    cost = FileCost(0.0, 0.0, {"test_a": 20.0, "test_c": 1.0})
    assert len(shard.split_file("f.py", cost, source(*functions), 4)) == 1, why


@pytest.mark.parametrize(("groups", "parts"), [(1, 1), (2, 2), (3, 3), (9, 3)])
def test_never_more_parts_than_groups_and_the_rest_is_never_empty(groups: int, parts: int) -> None:
    cost = FileCost(0.0, 0.0, {"test_a": 20.0, "test_b": 20.0, "test_c": 20.0})
    items = shard.split_file("f.py", cost, source("test_a", "test_b", "test_c"), groups)
    assert len(items) == parts
    assert all(shard.pack(items, groups)[i] for i in range(parts))


@pytest.mark.parametrize(
    ("total", "parts"), [(shard.SPLIT_FILE_S - 0.01, 1), (shard.SPLIT_FILE_S, 2)]
)
def test_short_files_stay_whole(total: float, parts: int) -> None:
    cost = FileCost(0.0, 0.0, {"test_a": total - 1.0, "test_b": 1.0})
    assert len(shard.split_file("f.py", cost, source("test_a", "test_b"), 4)) == parts


# ---------------------------------------------------------------- 分组
def test_parts_of_one_file_never_share_a_group(tmp_path: Path) -> None:
    write(tmp_path, "services/x/tests/test_big.py", "test_a", "test_b", "test_c")
    write(tmp_path, "services/x/tests/test_small.py", "test_a")
    big = FileCost(0.0, 0.0, {"test_a": 20.0, "test_b": 9.0, "test_c": 1.0})
    items = shard.make_items(tmp_path, 3, {"services/x/tests/test_big.py": big}, {})
    for group in shard.pack(items, 3):
        assert sum("test_big.py" in arg and not arg.startswith("--") for arg in group) <= 1


def test_the_rest_moves_away_even_when_its_group_is_the_lightest(tmp_path: Path) -> None:
    """--deselect 对整个进程生效：慢用例与「其余」同组的话，那条慢用例会被一起去掉。"""
    big = write(tmp_path, "services/x/tests/test_big.py", "test_a", "test_b")
    other = write(tmp_path, "services/x/tests/test_other.py", "test_a")
    known = {
        big: FileCost(0.0, 0.0, {"test_a": 14.0, "test_b": 1.0}),
        other: FileCost(0.0, 0.0, {"test_a": 30.0}),
    }
    first, second = shard.pack(shard.make_items(tmp_path, 2, known, {}), 2)
    assert first == (other, big, f"--deselect={big}::test_a")
    assert second == (f"{big}::test_a",)


def test_every_file_lands_in_exactly_one_group_without_a_cache() -> None:
    items = shard.make_items(REPO, 4, {}, shard.load_weights(shard.WEIGHTS_FILE))
    packed = [arg for group in shard.pack(items, 4) for arg in group]
    assert sorted(packed) == list(shard.find_files(REPO))
    assert f"scripts/tests/{Path(__file__).name}" in packed


def test_plan_is_the_same_every_time_so_ci_groups_add_up() -> None:
    args = [sys.executable, "scripts/shard.py", "plan", "4"]
    whole = subprocess.run(args, cwd=REPO, capture_output=True, text=True, check=True).stdout
    single = [
        subprocess.run([*args, "--only", str(i)], cwd=REPO, capture_output=True, text=True,
                       check=True).stdout
        for i in range(1, 5)
    ]  # fmt: skip
    assert "".join(single) == whole


def test_more_groups_than_files_and_no_files_at_all(tmp_path: Path) -> None:
    write(tmp_path, "packages/x/tests/test_a.py", "test_a")
    assert [len(g) for g in shard.pack(shard.make_items(tmp_path, 3, {}, {}), 3)] == [1, 0, 0]
    assert shard.pack((), 2) == ((), ())
    with pytest.raises(shard.ShardError):
        shard.pack((), 0)


def test_known_cost_wins_over_weights_wins_over_size(tmp_path: Path) -> None:
    for name in ("a", "b", "c"):
        write(tmp_path, f"packages/x/tests/test_{name}.py", "test_x")
    known = {"packages/x/tests/test_a.py": FileCost(1.0, 1.0, {})}
    weights = {"packages/x/tests/test_a.py": 9.0, "packages/x/tests/test_b.py": 7.0}
    a, b, c = (item.cost_s for item in shard.make_items(tmp_path, 2, known, weights))
    assert (a, b) == (1.0, 7.0)
    assert 0 < c < 0.1


# ---------------------------------------------------------------- 缓存
def test_learning_replaces_files_that_ran_and_forgets_deleted_ones(tmp_path: Path) -> None:
    kept = write(tmp_path, "packages/x/tests/test_kept.py", "test_a")
    rerun = write(tmp_path, "packages/x/tests/test_rerun.py", "test_a")
    gone = "packages/x/tests/test_gone.py"
    cache = tmp_path / "out" / "times.json"
    shard.learn(cache, [*shard_rows(kept, 1.0), *shard_rows(rerun, 2.0)], tmp_path)
    shard.learn(cache, [*shard_rows(rerun, 5.0), *shard_rows(gone, 5.0)], tmp_path)
    assert {f: c.total_s for f, c in shard.load_cache(cache).items()} == {kept: 1.0, rerun: 5.0}


def shard_rows(file: str, seconds: float) -> tuple[Record, ...]:
    return rows(f"{file}::test_a", 0.0, seconds)


@pytest.mark.parametrize(
    "body", ["", "not json", "[]", '{"version": 0}', '{"version": 1, "files": {"a": 1}}']
)
def test_unreadable_cache_counts_as_none(tmp_path: Path, body: str) -> None:
    cache = tmp_path / "times.json"
    cache.write_text(body, "utf-8")
    assert shard.load_cache(cache) == {}
    assert shard.load_cache(tmp_path / "missing.json") == {}


def test_truncated_record_line_is_ignored(tmp_path: Path) -> None:
    log = tmp_path / "r.jsonl"
    log.write_text('{"id":"f.py::t","phase":"call","s":1,"outcome":"passed"}\n{"id":"f.', "utf-8")
    assert [row.node for row in shard.read_records([log])] == ["f.py::t"]


# ---------------------------------------------------------------- 核对
COLLECTED = ("a.py::test_1", "a.py::test_2[x y]", "", "2 tests collected in 0.01s")


def test_audit_counts_each_case_once() -> None:
    records = [*rows("a.py::test_1", 0, 0), Record("a.py::test_2[x y]", "setup", 0, "skipped")]
    assert shard.audit(COLLECTED, records) == "共 2 条：通过 1，失败 0，跳过 1"


def test_audit_counts_setup_and_teardown_failures_as_failed() -> None:
    records = [
        Record("a.py::test_1", "setup", 0, "failed"),
        *rows("a.py::test_2[x y]", 0, 0)[:2],
        Record("a.py::test_2[x y]", "teardown", 0, "failed"),
    ]
    assert "通过 0，失败 2" in shard.audit(COLLECTED, records)


@pytest.mark.parametrize(
    ("records", "word"),
    [
        (rows("a.py::test_1", 0, 0), "漏跑 1"),
        ((*rows("a.py::test_1", 0, 0) * 2, *rows("a.py::test_2[x y]", 0, 0)), "重复 1"),
        ((*rows("a.py::test_1", 0, 0), *rows("a.py::test_2[x y]", 0, 0), *rows("b.py::t", 0, 0)),
         "多跑 1"),
    ],
)  # fmt: skip
def test_audit_refuses_when_the_two_sides_differ(records: tuple[Record, ...], word: str) -> None:
    with pytest.raises(shard.ShardError, match=word):
        shard.audit(COLLECTED, records)
    with pytest.raises(shard.ShardError):
        shard.audit(["no tests ran"], ())


# ---------------------------------------------------------------- 插件 + 命令行走一遍
def test_plugin_records_every_phase_and_the_commands_understand_it(tmp_path: Path) -> None:
    case = tmp_path / "packages" / "x" / "tests" / "test_demo.py"
    case.parent.mkdir(parents=True)
    case.write_text(
        "import time, pytest\n"
        "@pytest.fixture(scope='module')\n"
        "def slow():\n    time.sleep(0.3)\n"
        "def test_one(slow): pass\n"
        "def test_two(slow): assert False\n"
        "@pytest.mark.skip(reason='x')\n"
        "def test_three(): pass\n",
        "utf-8",
    )
    env = {**os.environ, "PYTHONPATH": str(SCRIPTS), "PHASE_TIMES": str(tmp_path / "r.jsonl")}
    base = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--rootdir=."]

    def run(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            args, cwd=tmp_path, env=env, capture_output=True, text=True, check=False
        )

    assert run(*base, "-p", "phase_times", "packages").returncode == 1
    collected = tmp_path / "collected"
    collected.write_text(run(*base, "--collect-only", "packages").stdout, "utf-8")
    tool = [sys.executable, str(SCRIPTS / "shard.py")]
    checked = run(*tool, "audit", "collected", "r.jsonl")
    assert checked.stdout.strip() == "共 3 条：通过 1，失败 1，跳过 1", checked.stderr
    assert run(*tool, "learn", "r.jsonl", "--cache", "c/t.json").returncode == 0
    learned = json.loads((tmp_path / "c/t.json").read_text("utf-8"))["files"]
    assert learned["packages/x/tests/test_demo.py"]["fixture_s"] >= 0.3
    assert run(*tool, "plan", "2", "--only", "3").returncode == 1
    lost = run(*tool, "audit", "collected", "/dev/null")
    assert lost.returncode == 1
    assert "漏跑 3" in lost.stderr
