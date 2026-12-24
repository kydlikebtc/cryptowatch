"""把测试按耗时均分成几组并行跑；特别慢的文件拆到用例级。

耗时分两部分记：**准备**（夹具）与**执行**。拆开的每一份都要各自重建一次模块级夹具，所以：
- 以准备为主的文件不拆——拆了总耗时只会变大；
- 单独拿出去的慢用例按「执行 + 这个文件最贵的一次准备」计价。

慢文件里的慢用例单独成项（文件::用例），其余仍以「整个文件 + --deselect 那几条」成项：新加的用例
永远落在「其余」里，不会漏跑。--deselect 对整个进程生效，所以同一个文件拆出来的各份不能同组。

没有本机的耗时缓存时（全新克隆、CI）用仓库里的 test-weights.json 起步；两边都没有的文件按大小估。

用法（在仓库根执行）：
    shard.py plan <组数> [--cache 文件] [--only 序号]   每行一组 pytest 参数，空格分隔；序号从 1 起
    shard.py learn <记录…> --cache 文件                 用 phase_times 插件的记录更新缓存
    shard.py audit <collect-only 的输出> <记录…>        核对该跑的都跑了、没有重复，并打印合计
    shard.py export --cache 文件                        由缓存重新生成 test-weights.json
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

__all__ = ["FileCost", "Item", "audit", "learn", "main", "make_items", "pack", "read_records"]

ROOTS: Final = ("packages", "services", "tests", "scripts")
WEIGHTS_FILE: Final = Path(__file__).with_name("test-weights.json")
CACHE_VERSION: Final = 1

SPLIT_FILE_S: Final = 12.0
"""整个文件短于这么多秒就不拆。"""
SPLIT_CASE_S: Final = 4.0
"""执行时间达到这么多秒的用例才值得单独成项。"""
EXPORT_MIN_S: Final = 2.0
"""仓库里的权重只收这么慢以上的文件：其余的按大小估就够，文件也不会每次都变。"""
FALLBACK_BYTES_PER_S: Final = 30_000.0
"""没有任何记录的文件按大小估耗时；由全仓实测反推。"""
FALLBACK_MAX_S: Final = 2.0

_FAILED: Final = frozenset({"failed", "error"})


class ShardError(RuntimeError):
    """分不了组，或核对没有通过；消息直接给人看。"""


@dataclass(frozen=True, slots=True)
class FileCost:
    """一个测试文件的耗时。

    Attributes:
        setup_s: 各条用例的准备时间之和。
        fixture_s: 最贵的一次准备，视为模块级夹具：拆出去的每一份都要再付一次。
        calls: 用例函数（不含参数）→ 执行时间；参数化的合在一起。
    """

    setup_s: float
    fixture_s: float
    calls: Mapping[str, float] = field(default_factory=dict)

    @property
    def total_s(self) -> float:
        return self.setup_s + sum(self.calls.values())


@dataclass(frozen=True, slots=True)
class Item:
    """分组的最小单位。`clash` 是不能与它同组的文件（拆开过的文件才有）。"""

    cost_s: float
    args: tuple[str, ...]
    clash: str | None = None


@dataclass(frozen=True, slots=True)
class Record:
    """插件写的一行。"""

    node: str
    phase: str
    seconds: float
    outcome: str


def find_files(root: Path) -> tuple[str, ...]:
    """全部测试文件，相对仓库根。"""
    found = (path for name in ROOTS for path in (root / name).rglob("test_*.py"))
    return tuple(
        sorted(
            path.relative_to(root).as_posix()
            for path in found
            if "tests" in path.relative_to(root).parts
            and not {"node_modules", ".venv"} & set(path.parts)
        )
    )


def read_records(paths: Iterable[Path]) -> tuple[Record, ...]:
    """读插件的输出；最后一行可能因进程被杀而不完整，跳过。"""
    rows: list[Record] = []
    for path in paths:
        for line in path.read_text("utf-8").splitlines():
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            rows.append(Record(row["id"], row["phase"], float(row["s"]), row["outcome"]))
    return tuple(rows)


def costs_from(records: Iterable[Record]) -> dict[str, FileCost]:
    """按文件汇总。收尾阶段算进准备：它同样是每个进程都要付的夹具开销。"""
    setups: dict[str, dict[str, float]] = {}
    calls: dict[str, dict[str, float]] = {}
    for row in records:
        file, _, case = row.node.partition("::")
        function = case.partition("[")[0]
        by_case = setups.setdefault(file, {})
        spent = calls.setdefault(file, {})
        if row.phase == "call":
            spent[function] = spent.get(function, 0.0) + row.seconds
        else:
            by_case[case] = by_case.get(case, 0.0) + row.seconds
    return {
        file: FileCost(sum(cases.values()), max(cases.values(), default=0.0), calls[file])
        for file, cases in setups.items()
    }


def load_cache(path: Path | None) -> dict[str, FileCost]:
    """读耗时缓存；没有、读不懂或版本不对都当作没有，最多是这次分得不匀。"""
    if path is None or not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text("utf-8"))
        if raw["version"] != CACHE_VERSION:
            return {}
        return {
            file: FileCost(row["setup_s"], row["fixture_s"], row["calls"])
            for file, row in raw["files"].items()
        }
    except (KeyError, TypeError, AttributeError, json.JSONDecodeError):
        _warn(f"耗时缓存读不懂，按没有处理：{path.name}")
        return {}


def load_weights(path: Path) -> dict[str, float]:
    """仓库里的起步权重：文件 → 整个文件的秒数。"""
    if not path.is_file():
        return {}
    return {file: float(seconds) for file, seconds in json.loads(path.read_text("utf-8")).items()}


def learn(cache: Path, records: Sequence[Record], root: Path) -> dict[str, FileCost]:
    """把这次的耗时并进缓存：跑过的文件整份替换，已经不存在的文件删掉。"""
    existing = set(find_files(root))
    merged = {
        file: cost
        for file, cost in {**load_cache(cache), **costs_from(records)}.items()
        if file in existing
    }
    body = {
        "version": CACHE_VERSION,
        "files": {
            file: {"setup_s": cost.setup_s, "fixture_s": cost.fixture_s, "calls": dict(cost.calls)}
            for file, cost in merged.items()
        },
    }
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(body, ensure_ascii=False, sort_keys=True), "utf-8")
    return merged


def _separable(function: str, source: str) -> bool:
    """能不能单独拿出去：函数还在文件里，而且没有别的函数以它的名字开头。

    --deselect 按前缀匹配：去掉 test_a 会把 test_ab 一起去掉，那条就再也没有人跑了。
    """
    name = re.escape(function.rpartition("::")[2])
    return bool(re.search(rf"\bdef {name}\(", source)) and not re.search(rf"\bdef {name}\w", source)


def split_file(file: str, cost: FileCost, source: str, groups: int) -> tuple[Item, ...]:
    """一个文件 → 一项或几项。各份不能同组，所以最多 `groups` 份；「其余」里至少留一个用例。"""
    whole = (Item(cost.total_s, (file,)),)
    if cost.total_s < SPLIT_FILE_S or sum(cost.calls.values()) <= cost.setup_s:
        return whole
    slow = sorted(
        (
            (seconds, name)
            for name, seconds in cost.calls.items()
            if seconds >= max(SPLIT_CASE_S, cost.fixture_s) and _separable(name, source)
        ),
        reverse=True,
    )[: max(min(groups, len(cost.calls)) - 1, 0)]
    if not slow:
        return whole
    rest = (file, *(f"--deselect={file}::{name}" for _, name in slow))
    rest_s = max(cost.total_s - sum(seconds for seconds, _ in slow), 0.0)
    return (
        *(Item(seconds + cost.fixture_s, (f"{file}::{name}",), file) for seconds, name in slow),
        Item(rest_s, rest, file),
    )


def make_items(
    root: Path, groups: int, known: Mapping[str, FileCost], weights: Mapping[str, float]
) -> tuple[Item, ...]:
    """全部测试文件 → 分组单位；耗时依次取本机缓存、仓库里的权重、按大小估。"""
    items: list[Item] = []
    for file in find_files(root):
        path = root / file
        cost = known.get(file)
        if cost is not None:
            items.extend(split_file(file, cost, path.read_text("utf-8"), groups))
            continue
        guess = min(path.stat().st_size / FALLBACK_BYTES_PER_S, FALLBACK_MAX_S)
        items.append(Item(weights.get(file, guess), (file,)))
    return tuple(items)


def pack(items: Sequence[Item], groups: int) -> tuple[tuple[str, ...], ...]:
    """从最贵的开始，每次放进当前最轻的一组；拆开过的文件，「其余」与慢用例不同组。"""
    if groups < 1:
        raise ShardError("组数至少是 1")
    totals = [0.0] * groups
    members: list[list[str]] = [[] for _ in range(groups)]
    clashes: list[set[str]] = [set() for _ in range(groups)]
    for item in sorted(items, key=lambda it: (-it.cost_s, it.args)):
        free = [i for i in range(groups) if item.clash is None or item.clash not in clashes[i]]
        if not free:
            raise ShardError(f"分组太少，放不下 {item.args[0]}")
        target = min(free, key=lambda i: (totals[i], i))
        totals[target] += item.cost_s
        members[target].extend(item.args)
        if item.clash is not None:
            clashes[target].add(item.clash)
    return tuple(tuple(group) for group in members)


def audit(collected: Iterable[str], records: Sequence[Record]) -> str:
    """核对收集到的与实际跑过的是同一批，返回一行合计。

    Raises:
        ShardError: 有漏跑的、重复跑的，或什么都没收集到。
    """
    wanted = {line for line in collected if ".py::" in line and not line.startswith(" ")}
    ran = Counter(row.node for row in records if row.phase == "setup")
    missing = sorted(wanted - set(ran))
    extra = sorted(set(ran) - wanted)
    repeated = sorted(node for node, times in ran.items() if times > 1)
    if not wanted or missing or extra or repeated:
        sample = "、".join((*missing, *extra, *repeated)[:5])
        raise ShardError(
            f"收集到 {len(wanted)} 条，漏跑 {len(missing)}、多跑 {len(extra)}、重复 {len(repeated)}"
            f"：{sample}"
        )
    failed = {row.node for row in records if row.outcome in _FAILED}
    skipped = {row.node for row in records if row.outcome == "skipped"} - failed
    passed = len(wanted) - len(failed) - len(skipped)
    return f"共 {len(wanted)} 条：通过 {passed}，失败 {len(failed)}，跳过 {len(skipped)}"


def _export(cache: Path | None, target: Path) -> str:
    known = load_cache(cache)
    if not known:
        raise ShardError("没有耗时缓存可导出，先完整跑一次 make verify")
    slow = {file: round(cost.total_s, 1) for file, cost in sorted(known.items())}
    kept = {file: seconds for file, seconds in slow.items() if seconds >= EXPORT_MIN_S}
    target.write_text(json.dumps(kept, ensure_ascii=False, indent=2) + "\n", "utf-8")
    return f"写了 {len(kept)} 个文件的权重"


def _slowest(costs: Mapping[str, FileCost], count: int = 5) -> str:
    top = sorted(costs.items(), key=lambda kv: -kv[1].total_s)[:count]
    return "最慢的文件：" + "，".join(
        f"{Path(file).name} {cost.total_s:.0f}s（准备 {cost.setup_s:.0f}s）" for file, cost in top
    )


def _warn(text: str) -> None:
    print(f"[shard] {text}", file=sys.stderr)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="按耗时给测试分组")
    commands = parser.add_subparsers(dest="command", required=True)
    plan = commands.add_parser("plan", help="打印分组")
    plan.add_argument("groups", type=int)
    plan.add_argument("--only", type=int, help="只打印第几组，从 1 起")
    learner = commands.add_parser("learn", help="更新耗时缓存")
    learner.add_argument("records", type=Path, nargs="+")
    checker = commands.add_parser("audit", help="核对没有漏跑")
    checker.add_argument("collected", type=Path)
    checker.add_argument("records", type=Path, nargs="+")
    export = commands.add_parser("export", help="重新生成 test-weights.json")
    for command in (plan, learner, export):
        command.add_argument("--cache", type=Path, required=command is not plan)
    return parser


def _plan(args: argparse.Namespace, root: Path) -> str:
    groups: int = args.groups
    if args.only is not None and not 1 <= args.only <= groups:
        raise ShardError(f"序号要在 1 到 {groups} 之间")
    items = make_items(root, groups, load_cache(args.cache), load_weights(WEIGHTS_FILE))
    packed = pack(items, groups)
    chosen = packed if args.only is None else (packed[args.only - 1],)
    return "\n".join(" ".join(group) for group in chosen)


def main(argv: Sequence[str] | None = None) -> int:
    """命令行入口，返回退出码。"""
    args = _parser().parse_args(argv)
    root = Path.cwd()
    try:
        if args.command == "plan":
            print(_plan(args, root))
        elif args.command == "learn":
            records = read_records(args.records)
            learn(args.cache, records, root)
            print(_slowest(costs_from(records)))
        elif args.command == "audit":
            print(audit(args.collected.read_text("utf-8").splitlines(), read_records(args.records)))
        else:
            print(_export(args.cache, WEIGHTS_FILE))
    except ShardError as exc:
        _warn(str(exc))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
