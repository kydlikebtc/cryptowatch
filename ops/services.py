#!/usr/bin/env python3
"""macOS：让四个服务登录后自动运行，退出后自动拉起（launchd 用户代理）。

用法（一般经 `make services-*` 调用）：
  ops/services.py install | uninstall | status | rotate-logs
  ops/services.py start | stop | restart [relay|market|chain|squeeze …]

每个服务一个任务 `crypto-desk.<服务>`，由 ops/run-service.sh 启动；另有两个每天跑一次的：
`crypto-desk.logs` 轮换日志，`crypto-desk.backup` 备份各个库（ops/local-data.sh）。
任务定义写在 ~/Library/LaunchAgents，里面只有路径，密钥与配置仍只在 .env.dev。
`stop` 之后下次登录还会起，不想再自动运行用 `uninstall`。

动手之前先检查，不通过就一个服务都不动：有手动起的同名服务（两个进程写同一个库会互相打架）、
任务是从另一份仓库装的（任务名全机唯一，装过来会把那边正在跑的换到这边的库上），都拒绝。
退出码：0 成功；1 没做成（原因在标准错误），或 status 时有服务没在运行、数据不新鲜、备份没按时做成；
2 用法不对。只依赖标准库。
"""

from __future__ import annotations

import argparse
import gzip
import os
import plistlib
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Final, NamedTuple
from xml.parsers.expat import ExpatError

import service_health

ROOT: Final = Path(__file__).resolve().parent.parent
PREFIX: Final = "crypto-desk"
# 启动顺序：别的服务都往中继发，中继最先起、最后停。
SERVICES: Final = ("relay", "market", "chain", "squeeze")
LOGS_JOB: Final = "logs"
BACKUP_JOB: Final = "backup"
JOBS: Final = (*SERVICES, LOGS_JOB, BACKUP_JOB)

# 收到停止信号后最多等多久才强制结束：链上服务收尾最慢，容器里给的是 45 秒。
EXIT_TIMEOUT_S: Final = 60
# 退出后至少隔多久再拉起（从上一次启动算）。
THROTTLE_S: Final = 15
# launchd 默认只给 256 个文件句柄，几十条连接加上数据库文件不够宽裕。
MAX_FILES: Final = 8192
# 每天一次的任务：到点时电脑睡着就等醒来补跑，关着机的那天就没有。
ROTATE_AT: Final = {"Hour": 4, "Minute": 10}
BACKUP_AT: Final = {"Hour": 4, "Minute": 30}
ROTATE_MIN_BYTES: Final = 20 * 1024 * 1024
KEEP_ARCHIVES: Final = 14
LOAD_TRIES: Final = 3

PROXY_NAMES: Final = ("MARKET_HTTP_PROXY", "CHAIN_HTTP_PROXY", "SQUEEZE_HTTP_PROXY")
SHELL_PROXY_NAMES: Final = (
    "HTTPS_PROXY",
    "https_proxy",
    "HTTP_PROXY",
    "http_proxy",
    "ALL_PROXY",
    "all_proxy",
)

_ASSIGNED = re.compile(r"^(?:export )?([A-Z][A-Z0-9_]*)=(?=\S)", re.MULTILINE)
# 只认第一层的字段：嵌套的块里也有叫 pid、state 的，缩进更深。
_FIELD = re.compile(
    r"^\t(pid|runs|last exit code|last terminating signal|last exit reason) = (.+)$", re.MULTILINE
)
_SERVICE_PROCESS = re.compile(r"^\s*(\d+)\s.*\s-m (relay|market|chain|squeeze) (?:serve|run)\s*$")


class ServicesError(Exception):
    """没做成；消息直接给人看。"""


class Job(NamedTuple):
    """launchd 里一个任务的现状；没加载时只有 loaded 有意义。"""

    loaded: bool
    pid: int | None = None
    runs: str = "?"
    last_exit: str = ""


# ---------------------------------------------------------------- launchd
def _launchctl(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["launchctl", *args], capture_output=True, text=True, check=False)


def _domain() -> str:
    return f"gui/{os.getuid()}"


def _target(name: str) -> str:
    return f"{_domain()}/{PREFIX}.{name}"


def _plist_path(name: str) -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{PREFIX}.{name}.plist"


def _job(name: str) -> Job:
    done = _launchctl("print", _target(name))
    if done.returncode != 0:
        return Job(loaded=False)
    fields = dict(_FIELD.findall(done.stdout))
    pid = fields.get("pid", "")
    return Job(
        loaded=True,
        pid=int(pid) if pid.isdigit() else None,
        runs=fields.get("runs", "?"),
        last_exit=_describe_exit(fields),
    )


def _describe_exit(fields: Mapping[str, str]) -> str:
    """上一次是怎么结束的：launchd 只给退出码、信号、系统终止原因里的一种；还没结束过为空。"""
    if "last terminating signal" in fields:
        return f"上次被信号结束：{fields['last terminating signal']}"
    if "last exit reason" in fields:
        return f"上次被系统结束：{fields['last exit reason']}"
    code = fields.get("last exit code", "")
    return f"上次退出码 {code}" if code[:1].isdigit() else ""


def _definition(name: str) -> dict[str, object]:
    """任务定义。不放环境变量：配置只有 .env.dev 一处，这个文件别的程序也读得到。"""
    if name == LOGS_JOB:
        python, script = str(ROOT / ".venv/bin/python"), str(ROOT / "ops/services.py")
        return _daily(name, [python, script, "rotate-logs"], ROTATE_AT)
    if name == BACKUP_JOB:
        return _daily(name, [str(ROOT / "ops/local-data.sh"), "backup"], BACKUP_AT)
    return {
        "Label": f"{PREFIX}.{name}",
        "ProgramArguments": [str(ROOT / "ops/run-service.sh"), name],
        "RunAtLoad": True,
        "KeepAlive": True,
        "ThrottleInterval": THROTTLE_S,
        "ExitTimeOut": EXIT_TIMEOUT_S,
        # 不写这一项，系统会限制处理器与磁盘用量，实时价和算得久的那几步都会变慢。
        "ProcessType": "Interactive",
        "SoftResourceLimits": {"NumberOfFiles": MAX_FILES},
    }


def _daily(name: str, command: Sequence[str], at: Mapping[str, int]) -> dict[str, object]:
    """每天跑一次、跑完就退出的任务；输出都接在 data/services.log 后面。"""
    output = str(ROOT / "data" / "services.log")
    return {
        "Label": f"{PREFIX}.{name}",
        "ProgramArguments": list(command),
        "StartCalendarInterval": dict(at),
        # 正做着时被重装或卸载打断：给它时间做完手头这一步、写下「没有成功」。
        "ExitTimeOut": EXIT_TIMEOUT_S,
        "StandardOutPath": output,
        "StandardErrorPath": output,
    }


def _wait_limit(default_s: float) -> float:
    """等待上限；测试用 CRYPTO_DESK_WAIT_S 调短。"""
    override = os.environ.get("CRYPTO_DESK_WAIT_S")
    return min(default_s, float(override)) if override else default_s


def _unload(name: str) -> bool:
    """停掉并等它真正退出；本来就没加载返回 False。没等到就报错：旧进程还在时不能起第二份。"""
    if not _job(name).loaded:
        return False
    done = _launchctl("bootout", _target(name))
    deadline = time.monotonic() + _wait_limit(EXIT_TIMEOUT_S + 15)
    while _job(name).loaded:
        if time.monotonic() > deadline:
            detail = done.stderr.strip()
            raise ServicesError(f"{name} 还没停下来，没有往下做{f'（{detail}）' if detail else ''}")
        time.sleep(0.2)
    return True


def _load(name: str) -> None:
    """加载并起来。刚停完就加载偶尔会被系统拒绝，隔一会儿再试两次。"""
    for attempt in range(LOAD_TRIES):
        if attempt:
            time.sleep(_wait_limit(1))
        done = _launchctl("bootstrap", _domain(), str(_plist_path(name)))
        if done.returncode == 0:
            return
    detail = done.stderr.strip() or f"launchctl 退出码 {done.returncode}"
    raise ServicesError(
        f"{name} 没有加载成功：{detail}（看看「系统设置 → 通用 → 登录项」里是不是关掉了它）"
    )


def _load_all(names: Iterable[str]) -> None:
    """逐个加载；有失败的也接着起其余的，最后一起报。"""
    failed: list[str] = []
    for name in names:
        try:
            _load(name)
        except ServicesError as error:
            failed.append(str(error))
    if failed:
        raise ServicesError("；".join(failed))


def _unload_all(names: Sequence[str]) -> None:
    """反着启动顺序停，准备重起。有一个停不下来就不往下做，这次已经停掉的先起回来。"""
    stopped: list[str] = []
    for name in reversed(names):
        try:
            if _unload(name):
                stopped.append(name)
        except ServicesError as error:
            try:
                _load_all(reversed(stopped))
            except ServicesError as again:
                raise ServicesError(f"{error}；{again}") from error
            raise


# ---------------------------------------------------------------- 启动前的检查
def _assigned(env_file: Path) -> frozenset[str]:
    """文件里填了值的变量名。"""
    return frozenset(_ASSIGNED.findall(env_file.read_text(encoding="utf-8")))


def _require_ready() -> None:
    if shutil.which("launchctl") is None:
        raise ServicesError("找不到 launchctl：自动运行只支持 macOS，Linux 上用 ops/compose.yml")
    for path in (ROOT / ".env.dev", ROOT / ".venv/bin/python"):
        if not path.exists():
            raise ServicesError(f"没有 {path.relative_to(ROOT)}，先跑一次 make setup")


def _warnings(assigned: frozenset[str], shell: Mapping[str, str]) -> list[str]:
    found: list[str] = []
    missing = [name for name in PROXY_NAMES if name not in assigned]
    if missing and any(shell.get(name) for name in SHELL_PROXY_NAMES):
        found.append(
            "这个终端走代理，但自动运行的服务读不到终端里的设置；"
            f"要走代理就在 .env.dev 里填 {'、'.join(missing)}"
        )
    if "CHAIN_MARKET_DB_URL" not in assigned:
        found.append(".env.dev 里没有 CHAIN_MARKET_DB_URL：交易所估算、清算估算与全景图会没有数据")
    if not (ROOT / "web/dist/index.html").exists():
        found.append("页面还没构建，中继不会提供页面：先跑 make build-web")
    return found


def _refuse_unmanaged(names: Sequence[str]) -> None:
    """要起的服务里，有不归 launchd 管的进程在跑就拒绝。"""
    listing = subprocess.run(
        ["ps", "-axww", "-o", "pid=,command="], capture_output=True, text=True, check=True
    )
    managed = {_job(name).pid for name in names}
    others = [
        f"{match[2]}（进程 {match[1]}）"
        for match in map(_SERVICE_PROCESS.match, listing.stdout.splitlines())
        if match and match[2] in names and int(match[1]) not in managed
    ]
    if others:
        raise ServicesError(
            f"还有别处起的服务在跑：{'、'.join(others)}。先停掉它们，免得两个进程写同一个库"
        )


def _installed_program(path: Path) -> Path | None:
    """任务定义里写的程序；文件坏了、认不出来的为 None：重装会盖掉它，卸载会删掉它。"""
    try:
        return Path(plistlib.loads(path.read_bytes())["ProgramArguments"][0])
    except (ValueError, ExpatError, LookupError, TypeError):
        return None


def _refuse_other_checkout() -> None:
    """任务是从另一份还在的仓库装的就拒绝；那份仓库已经挪走或删掉的，可以在这里重装。"""
    for name in SERVICES:
        path = _plist_path(name)
        if not path.exists():
            continue
        program = _installed_program(path)
        if program is None:
            continue
        if program.exists() and program.resolve() != ROOT / "ops/run-service.sh":
            owner = program.parent.parent
            raise ServicesError(
                f"自动运行是从 {owner} 安装的，到那边操作；"
                "要换成这一份，先在那边 make services-uninstall"
            )


def _preflight(names: Sequence[str]) -> None:
    """起或重启之前的全部检查：都通过才能动正在跑的服务。"""
    if any(not _plist_path(name).exists() for name in names):
        raise ServicesError("还没安装，先跑 make services-install")
    _require_ready()
    _refuse_unmanaged(names)


# ---------------------------------------------------------------- 子命令
def _ordered(names: Sequence[str]) -> tuple[str, ...]:
    return tuple(name for name in SERVICES if not names or name in names)


def _confirm_running(names: Sequence[str]) -> None:
    """等几秒再看：配置不对的服务起来一两秒就退出。"""
    time.sleep(_wait_limit(4))
    down = [name for name in names if _job(name).pid is None]
    if down:
        logs = "、".join(f"data/{name}.log" for name in down)
        raise ServicesError(
            f"{'、'.join(down)} 起来就退出了，原因看 {logs}；launchd 会每隔 {THROTTLE_S} 秒再试"
        )


def _write_definition(name: str) -> None:
    path = _plist_path(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    draft = path.with_suffix(".tmp")
    draft.write_bytes(plistlib.dumps(_definition(name)))
    draft.replace(path)


def install() -> None:
    _require_ready()
    _refuse_unmanaged(SERVICES)
    for warning in _warnings(_assigned(ROOT / ".env.dev"), os.environ):
        print(f"注意：{warning}", file=sys.stderr)
    (ROOT / "data").mkdir(exist_ok=True)
    _unload_all(JOBS)
    for name in JOBS:
        _write_definition(name)
    _load_all(JOBS)
    _confirm_running(SERVICES)
    print(
        f"已安装：登录后自动运行 {ROOT} 里的四个服务，退出后自动拉起；"
        "每天 04:30 备份一次。看状态用 make services-status"
    )


def uninstall() -> None:
    for name in reversed(JOBS):
        _unload(name)
        _plist_path(name).unlink(missing_ok=True)
    print("已卸载：四个服务都停了，不会再自动运行。数据与日志都还在 data/")


def start(names: Sequence[str]) -> None:
    _preflight(names)
    _load_all([name for name in names if not _job(name).loaded])
    _confirm_running(names)
    print(f"都在运行：{'、'.join(names)}")


def restart(names: Sequence[str]) -> None:
    _preflight(names)
    _unload_all(names)
    _load_all(names)
    _confirm_running(names)
    print(f"已重启：{'、'.join(names)}")


def stop(names: Sequence[str]) -> None:
    for name in reversed(names):
        print(f"{name} {'已停' if _unload(name) else '本来就没在运行'}")


def status() -> int:
    """逐个打印现状；四个服务都在运行而且数据新鲜、备份按时做成才算 0。"""
    env = service_health.read_env(ROOT)
    readings = {name: _service_reading(name, env) for name in SERVICES}
    readings[BACKUP_JOB] = _backup_reading(env)
    for name, reading in readings.items():
        print(f"{name:<8}{reading.text}")
    return 0 if all(reading.ok for reading in readings.values()) else 1


def _service_reading(name: str, env: Mapping[str, str] | None) -> service_health.Reading:
    job = _job(name)
    if not job.loaded:
        absent = "已停" if _plist_path(name).exists() else "没有安装"
        return service_health.Reading(False, absent)
    history = f"  启动过 {job.runs} 次  {job.last_exit}".rstrip()
    if job.pid is None:
        text = f"反复退出，等着再拉起（看 data/{name}.log）{history}"
        return service_health.Reading(False, text)
    working = service_health.service(name, ROOT, env or {})
    return service_health.Reading(working.ok, f"运行中  pid {job.pid}{history}  {working.text}")


def _backup_reading(env: Mapping[str, str] | None) -> service_health.Reading:
    if not _job(BACKUP_JOB).loaded or not _plist_path(BACKUP_JOB).exists():
        hint = "没有安装，不会自动备份；重跑一次 make services-install 就装上"
        return service_health.Reading(False, hint)
    return service_health.backup(ROOT, env, _plist_path(BACKUP_JOB).stat().st_mtime)


def rotate_logs() -> None:
    """压缩留存超过上限的日志再清空原文件。服务一直开着这个文件、每次都接在末尾写，清空后会从头接着写；

    读完到清空之间写进来的几行会丢，只有几毫秒。压缩没成功时原文件不动。
    """
    folder = ROOT / "data" / "logs"
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().astimezone().strftime("%Y%m%d-%H%M%S")
    for name in SERVICES:
        source = ROOT / "data" / f"{name}.log"
        if not source.exists() or source.stat().st_size < ROTATE_MIN_BYTES:
            continue
        target = folder / f"{name}-{stamp}.log.gz"
        draft = target.with_suffix(".tmp")
        try:
            with source.open("rb") as raw, gzip.open(draft, "wb") as packed:
                shutil.copyfileobj(raw, packed)
            draft.replace(target)
        finally:
            draft.unlink(missing_ok=True)
        os.truncate(source, 0)
        archives = sorted(folder.glob(f"{name}-[0-9]*-[0-9]*.log.gz"))
        for old in archives[:-KEEP_ARCHIVES]:
            old.unlink()
        print(f"{stamp} 已轮换 {source.name} → {target.name}", flush=True)


def _parse(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="让四个服务登录后自动运行（macOS launchd）")
    commands = parser.add_subparsers(dest="command", required=True)
    for command in ("install", "uninstall", "status", "rotate-logs"):
        commands.add_parser(command)
    for command in ("start", "stop", "restart"):
        # 不用 choices：nargs="*" 加 choices 时，一个都不给会被当成不合法。
        commands.add_parser(command).add_argument("names", nargs="*", metavar="服务")
    args = parser.parse_args(argv)
    unknown = [name for name in getattr(args, "names", []) if name not in SERVICES]
    if unknown:
        parser.error(f"不认识的服务：{'、'.join(unknown)}（可选 {'、'.join(SERVICES)}）")
    return args


def _run(command: str, names: Sequence[str]) -> int:
    if command == "rotate-logs":
        rotate_logs()
        return 0
    # 状态也一样：进程是那边的，数据却会照这边的 .env.dev 去找，看着像全坏了。
    _refuse_other_checkout()
    match command:
        case "status":
            return status()
        case "install":
            install()
        case "uninstall":
            uninstall()
        case "start":
            start(names)
        case "stop":
            stop(names)
        case _:
            restart(names)
    return 0


def main(argv: Sequence[str]) -> int:
    args = _parse(argv)
    try:
        return _run(args.command, _ordered(getattr(args, "names", [])))
    except (ServicesError, OSError, subprocess.SubprocessError) as error:
        print(f"没有做成：{error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
