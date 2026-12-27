"""`make services-status` 用的读数：服务是不是还在产出数据、备份是不是按时做成了。

有进程不等于在干活：出站网络断开、密钥配错时进程照样活着，页面却停在旧数据上。
行情、链上、妖币用容器探活的同一份脚本（`ops/<服务>-healthcheck.py`）和同样的阈值判断，两种部署口径一致；
中继看它的 `/healthz`；备份看 `backup.sh` 每次结束时写的状态文件。

配置照 `.env.dev` 来，由 bash 解析：它是给 shell 读的，引号与变量引用自己拆容易拆错。
只取用得到的几个变量，密钥不会进到这里。只依赖标准库。
"""

from __future__ import annotations

import http.client
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Mapping
from pathlib import Path
from typing import Final, NamedTuple

# 距上次成功采集 / 发布超过多少秒算不新鲜；与 ops/compose.yml 里容器探活的默认值相同。
MAX_AGE_S: Final[Mapping[str, int]] = {"market": 300, "chain": 300, "squeeze": 1800}
# 备份每天一次；电脑睡着时会推迟到醒来，所以放宽到两天。
BACKUP_MAX_AGE_S: Final = 48 * 3600
RELAY_TIMEOUT_S: Final = 3.0
PROBE_TIMEOUT_S: Final = 10.0
MS_PER_S: Final = 1000.0

_WANTED: Final = (
    "RELAY_PUBLIC_HOST",
    "RELAY_PUBLIC_PORT",
    "RELAY_DATA_DIR",
    "BACKUP_STATUS_PATH",
    *(f"{name.upper()}_STATUS_PATH" for name in MAX_AGE_S),
    *(f"{name.upper()}_HEALTH_MAX_AGE_S" for name in MAX_AGE_S),
)
# 只打印设过的：留空的状态文件路径有自己的意思（不写状态文件），要和没设过分开。
_READ_ENV: Final = r"""
. ./.env.dev >/dev/null || exit 1
for name in "$@"; do
  if [ -n "${!name+set}" ]; then printf '%s=%s\0' "${name}" "${!name}"; fi
done
"""


class Reading(NamedTuple):
    """一项读数：`ok` 决定 status 的退出码，`text` 直接给人看。"""

    ok: bool
    text: str


def span(seconds: float) -> str:
    """把一段时长写成人话，只留一个单位。"""
    if seconds < 90:
        return f"{seconds:.0f} 秒"
    if seconds < 90 * 60:
        return f"{seconds / 60:.0f} 分钟"
    if seconds < 48 * 3600:
        return f"{seconds / 3600:.0f} 小时"
    return f"{seconds / 86400:.0f} 天"


def read_env(root: Path) -> dict[str, str] | None:
    """`.env.dev` 里用得到的变量；没有这个文件、读不了或有语法错误时为 None。"""
    done = subprocess.run(
        ["/bin/bash", "-c", _READ_ENV, "bash", *_WANTED],
        cwd=root,
        env={"HOME": str(Path.home())},  # launchd 起的服务有它，路径里可能用到
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if done.returncode != 0:
        return None
    pairs = (item.partition("=") for item in done.stdout.split("\0") if item)
    return {name: value for name, _, value in pairs}


def service(name: str, root: Path, env: Mapping[str, str]) -> Reading:
    """正在运行的服务有没有在干活。"""
    return _relay(env) if name == "relay" else _producer(name, root, env)


def _relay(env: Mapping[str, str]) -> Reading:
    host = env.get("RELAY_PUBLIC_HOST") or "127.0.0.1"
    # 监听全部网卡时从本机连回环地址；写 `::` 的只收 IPv6，127.0.0.1 连不上。
    host = {"0.0.0.0": "127.0.0.1", "::": "[::1]"}.get(host, host)  # noqa: S104
    url = f"http://{host}:{env.get('RELAY_PUBLIC_PORT') or '8080'}/healthz"
    # 终端里的代理设置对本机地址没有意义，明确不用。
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url, timeout=RELAY_TIMEOUT_S):
            return Reading(True, "接口正常")
    except (OSError, ValueError, http.client.HTTPException) as error:
        return Reading(False, f"接口没有响应（{url}：{error}）")


def _producer(name: str, root: Path, env: Mapping[str, str]) -> Reading:
    key = name.upper()
    path = env.get(f"{key}_STATUS_PATH", f"data/{name}.status.json")
    if not path:
        return Reading(True, f"{key}_STATUS_PATH 留空了，看不出数据新不新")
    try:
        done = subprocess.run(
            [sys.executable, str(root / "ops" / f"{name}-healthcheck.py")],
            cwd=root,
            env={
                f"{key}_HEALTH_STATUS_PATH": path,
                f"{key}_HEALTH_MAX_AGE_S": env.get(f"{key}_HEALTH_MAX_AGE_S")
                or str(MAX_AGE_S[name]),
                "PYTHONIOENCODING": "utf-8",
            },
            capture_output=True,
            encoding="utf-8",
            timeout=PROBE_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as error:
        return Reading(False, f"没能检查数据新不新：{error}")
    return _describe_probe(done.returncode == 0, _last_record(done.stderr))


def _last_record(text: str) -> Mapping[str, object]:
    """探活脚本的最后一行日志；不是 JSON 对象（脚本自己出错了）时为空。"""
    try:
        record = json.loads(text.strip().splitlines()[-1])
    except (IndexError, ValueError):
        return {}
    return record if isinstance(record, dict) else {}


def _describe_probe(healthy: bool, record: Mapping[str, object]) -> Reading:
    published = record.get("what") == "published"
    collected_age = _number(record.get("collected_age_s"))
    published_age = _number(record.get("published_age_s"))
    age = published_age if published else collected_age
    match record.get("event"):
        case "health.ok" if healthy and collected_age is not None and published_age is not None:
            return Reading(True, f"数据 {span(max(collected_age, published_age))}前更新")
        case "health.stale" if age is not None:
            what = "没有发布成功" if published else "没有采到新数据"
            return Reading(False, f"已经 {span(age)}{what}（刚启动的要等首轮跑完）")
        case "health.never":
            return Reading(False, f"还没有{'发布' if published else '采集'}成功过，首轮要等几分钟")
        case "health.status_missing":
            return Reading(False, "还没有写过运行状态，首轮要等几分钟")
        case _:
            detail = record.get("reason") or record.get("event") or "探活脚本没有给出结果"
            return Reading(False, f"没能检查数据新不新：{detail}")


def _number(value: object) -> float | None:
    return value if isinstance(value, int | float) and not isinstance(value, bool) else None


def backup(root: Path, env: Mapping[str, str] | None, installed_at: float) -> Reading:
    """每天的备份做成了没有。`installed_at` 是装上任务的时刻：刚装的还没轮到第一次，不算问题。"""
    if env is None:
        # 不带上 bash 的报错：它会把出错的那一行原样写出来，里面可能是密钥。
        return Reading(False, ".env.dev 读不了或有语法错误：备份做不了，服务下次重启也起不来")
    path = env.get("BACKUP_STATUS_PATH") or (
        f"{env.get('RELAY_DATA_DIR') or 'data'}/backup.status.json"
    )
    now = time.time()
    try:
        record = json.loads((root / path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        waited = now - installed_at
        return Reading(waited <= BACKUP_MAX_AGE_S, "还没有备份过，每天 04:30 一次")
    except (OSError, ValueError) as error:
        return Reading(False, f"读不了备份结果 {path}：{error}")
    if not isinstance(record, dict):
        return Reading(False, f"读不了备份结果 {path}：内容不是一个对象")
    return _describe_backup(record, now)


def _describe_backup(record: Mapping[str, object], now: float) -> Reading:
    last_ok, finished = _number(record.get("last_ok_ms")), _number(record.get("finished_ms"))
    since = (
        "从来没有成功过" if last_ok is None else f"上次成功是 {span(now - last_ok / MS_PER_S)}前"
    )
    if record.get("ok") is not True:
        when = "" if finished is None else f"（{span(now - finished / MS_PER_S)}前）"
        return Reading(False, f"最近一次没有成功{when}，{since}；原因看 data/services.log")
    if last_ok is None or now - last_ok / MS_PER_S > BACKUP_MAX_AGE_S:
        return Reading(False, f"{since}，本该每天 04:30 一次")
    shrunk = record.get("shrunk")
    if isinstance(shrunk, list) and shrunk:
        names = "、".join(str(name) for name in shrunk)
        return Reading(True, f"{since}；{names} 比之前小了一半以上，原来那份会一直留着")
    return Reading(True, since)
