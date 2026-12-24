"""推送前检查：密钥、只留在本机的文档与数据、绝对家目录、个人邮箱不进公开仓库。

用法（在仓库里执行，只用标准库）：
    leak_scan.py tree               工作区里会被提交的文件（已跟踪的，加上没被忽略的新文件）
    leak_scan.py history [<提交>]   某个提交（默认 HEAD）的全部历史：删掉的文件也还在历史里
    leak_scan.py push <远端名>      git 的 pre-push 钩子用，要推送的引用从标准输入读

`push` 逐个提交检查而不是只看最终结果：先提交了密钥、再提交一次删掉它，推上去照样能翻出来。

本机专用的词放在 `<git 目录>/info/leak-words`，每行一个，没有就跳过。它在 .git 里，不可能被提交，
所有工作区共用一份。另外会读本机的 .env.dev 与 ops/.env 类文件，确认其中的密钥取值没有被抄进要提交的
内容。不打印任何取值。

退出码：0 没有问题；1 有命中；2 检查本身没做成（按「不能放行」处理）。
"""

from __future__ import annotations

import subprocess
import sys
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from leak_rules import Finding, RuleError, Rules, env_secrets, load_words

__all__ = ["Hit", "ScanError", "main"]

EXIT_OK: Final = 0
EXIT_FOUND: Final = 1
EXIT_ERROR: Final = 2

_WORDS_FILE: Final = Path("info", "leak-words")
_ENV_GLOBS: Final = (".env", ".env.*", "ops/.env", "ops/.env.*")
_TEMPLATE_SUFFIX: Final = ".example"
_SUBMODULE_MODE: Final = "160000"
_MAX_REPORTED: Final = 50


class ScanError(RuntimeError):
    """git 命令失败，或输入不是预期的格式。"""


@dataclass(frozen=True, slots=True)
class Hit:
    """一处命中，以及它出现在哪个提交里（工作区里的文件为空）。"""

    finding: Finding
    commit: str = ""


@dataclass(frozen=True, slots=True)
class _Blob:
    """某个提交新增或改动的一个文件。"""

    commit: str
    sha: str
    path: str


def _git(*args: str, stdin: bytes | None = None) -> bytes:
    done = subprocess.run(["git", *args], input=stdin, capture_output=True, check=False)
    if done.returncode != 0:
        reason = done.stderr.decode("utf-8", "replace").strip()
        raise ScanError(f"git {args[0]} 失败（{done.returncode}）: {reason}")
    return done.stdout


def _split(raw: bytes) -> list[str]:
    return [part.decode("utf-8", "surrogateescape") for part in raw.split(b"\0") if part]


def _load_rules(root: Path) -> Rules:
    """通用规则加上本机的词表与密钥取值；主工作区与当前工作区的环境变量文件都看。"""
    common = Path(_git("rev-parse", "--path-format=absolute", "--git-common-dir").decode().strip())
    words_file = common / _WORDS_FILE
    try:
        words = load_words(words_file.read_text("utf-8")) if words_file.is_file() else ()
    except RuleError as exc:
        raise ScanError(f"{_WORDS_FILE} {exc}") from exc
    files = {
        path
        for base in {root, common.parent}
        for pattern in _ENV_GLOBS
        for path in base.glob(pattern)
        if path.is_file() and path.suffix != _TEMPLATE_SUFFIX
    }
    secrets = env_secrets(path.read_text("utf-8", "replace") for path in sorted(files))
    _say(f"规则就绪：本机专用词 {len(words)} 条，本机密钥取值 {len(secrets)} 个")
    return Rules(words, secrets)


def _scan_tree(root: Path, rules: Rules) -> Iterator[Hit]:
    listed = _split(
        _git("-C", str(root), "ls-files", "-z", "--cached", "--others", "--exclude-standard")
    )
    names = [name for name in dict.fromkeys(listed) if (root / name).is_file()]
    _say(f"检查工作区里的 {len(names)} 个文件")
    for name in names:
        yield from (Hit(found) for found in rules.check_path(name))
        text = (root / name).read_bytes().decode("utf-8", "replace")
        yield from (Hit(found) for found in rules.check_text(name, text))


def _changed(commit: str) -> Iterator[_Blob]:
    """这个提交相对每个父提交新增或改动的文件；合并提交里手工改过的内容也在内。"""
    raw = _split(
        _git("diff-tree", "--root", "-r", "-m", "-z", "--no-commit-id", "--no-renames", "--raw",
             "--no-abbrev", "--diff-filter=AMT", commit)
    )  # fmt: skip
    for meta, path in zip(raw[::2], raw[1::2], strict=True):
        _, mode, _, sha, _ = meta.split(" ")
        if mode != _SUBMODULE_MODE:
            yield _Blob(commit, sha, path)


def _read_blobs(shas: Sequence[str]) -> Iterator[tuple[str, bytes]]:
    """一次取出全部内容；逐个起 git 进程的话，首次推送几千个文件要等几分钟。"""
    out = _git("cat-file", "--batch", stdin="".join(f"{sha}\n" for sha in shas).encode())
    offset = 0
    for sha in shas:
        end = out.index(b"\n", offset)
        header = out[offset:end].split(b" ")
        if len(header) != 3 or header[1] != b"blob":
            raise ScanError(f"读不到对象 {sha[:12]}")
        size = int(header[2])
        yield sha, out[end + 1 : end + 1 + size]
        offset = end + 1 + size + 1


def _scan_commits(commits: Sequence[str], rules: Rules) -> Iterator[Hit]:
    """逐个提交检查路径、内容与提交说明；同一份内容在同一路径下只看一次，记在最早的提交上。"""
    _say(f"检查 {len(commits)} 个提交")
    seen: dict[tuple[str, str], _Blob] = {}
    for commit in commits:
        message = _git("log", "-1", "--format=%B", commit).decode("utf-8", "replace")
        yield from (Hit(found, commit) for found in rules.check_text("（提交说明）", message))
        for blob in _changed(commit):
            seen.setdefault((blob.sha, blob.path), blob)
    for blob in seen.values():
        yield from (Hit(found, blob.commit) for found in rules.check_path(blob.path))
    contents = dict.fromkeys(blob.sha for blob in seen.values())
    paths: dict[str, list[_Blob]] = {sha: [] for sha in contents}
    for blob in seen.values():
        paths[blob.sha].append(blob)
    for sha, body in _read_blobs(tuple(contents)):
        text = body.decode("utf-8", "replace")
        for blob in paths[sha]:
            yield from (Hit(found, blob.commit) for found in rules.check_text(blob.path, text))


def _commits(*revs: str) -> list[str]:
    return _git("rev-list", "--reverse", "--topo-order", *revs).decode().split()


def _is_null(sha: str) -> bool:
    return set(sha) == {"0"}


def _has_commit(sha: str) -> bool:
    try:
        _git("cat-file", "-e", f"{sha}^{{commit}}")
    except ScanError:
        return False
    return True


def _pushed_commits(remote: str, lines: Iterable[str]) -> list[str]:
    """标准输入的每行是「本地引用 本地提交 远端引用 远端提交」→ 远端还没有的提交。"""
    found: dict[str, None] = {}
    for line in lines:
        fields = line.split()
        if not fields:
            continue
        if len(fields) != 4:
            raise ScanError(f"读不懂 pre-push 的输入（{len(fields)} 列）")
        _, local, _, known = fields
        if _is_null(local):
            continue  # 删除远端分支，没有内容要推
        exclude = [] if _is_null(known) or not _has_commit(known) else [known]
        for commit in _commits(local, "--not", f"--remotes={remote}", *exclude):
            found[commit] = None
    return list(found)


def _say(text: str) -> None:
    print(f"[leak-scan] {text}", file=sys.stderr)


def _report(hits: Sequence[Hit]) -> int:
    if not hits:
        _say("没有发现问题")
        return EXIT_OK
    for hit in hits[:_MAX_REPORTED]:
        where = f":{hit.finding.line}" if hit.finding.line else ""
        commit = f"（提交 {hit.commit[:12]}）" if hit.commit else ""
        path = hit.finding.path.encode("utf-8", "replace").decode("utf-8")
        _say(f"{hit.finding.rule}  {path}{where}{commit}")
    if len(hits) > _MAX_REPORTED:
        _say(f"…… 另有 {len(hits) - _MAX_REPORTED} 处")
    _say(f"共 {len(hits)} 处。已提交的要改写那个提交，再提交一次删掉它没有用；推出去过的密钥要换掉")
    return EXIT_FOUND


def _run(args: Sequence[str], stdin: Iterable[str]) -> int:
    match list(args):
        case ["tree" | "history" | "push" as mode, *rest] if len(rest) <= 1:
            pass
        case _:
            raise ScanError("用法：leak_scan.py tree | history [<提交>] | push <远端名>")
    root = Path(_git("rev-parse", "--show-toplevel").decode().strip())
    rules = _load_rules(root)
    if mode == "tree":
        return _report(tuple(_scan_tree(root, rules)))
    if mode == "history":
        commits = _commits(rest[0] if rest else "HEAD")
    else:
        commits = _pushed_commits(rest[0] if rest else "origin", stdin)
    return _report(tuple(_scan_commits(commits, rules)))


def main(argv: Sequence[str] | None = None) -> int:
    """命令行入口，返回退出码。"""
    try:
        return _run(sys.argv[1:] if argv is None else argv, sys.stdin)
    except (ScanError, OSError) as exc:
        _say(f"检查没有做成，按不能放行处理：{exc}")
        return EXIT_ERROR


if __name__ == "__main__":
    sys.exit(main())
