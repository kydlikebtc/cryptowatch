#!/usr/bin/env python3
"""链上服务（chain）的容器探活：看它上次**成功采集**与**成功发布**是什么时候。

chain 没有 HTTP 端口可探。它每轮结束都会把这两个时刻写进运行状态文件
（`CHAIN_STATUS_PATH`，见 `chain.runtime.status`）；两者距今都不超过阈值才算健康。

不看库文件的修改时间：发布全部被拒（密钥配错、中继还没升级到认识新块的版本）时库照样每几秒写一次，
那只能证明进程活着，证明不了「还在产出数据」。

状态文件里的覆盖率、近一小时 Hyperliquid 权重、内存占用与近一小时的发布成功 / 重试 / 放弃次数只写进
日志供排障，**不参与判定**：冷启动的头一两个小时覆盖率本来就低，Hyperliquid 停用时前两项是 null，
都不是「该重启容器」的理由。

必填环境变量（没有默认值，缺失即按配置错误退出）：
  CHAIN_HEALTH_STATUS_PATH  状态文件路径，如 /data/chain.status.json
  CHAIN_HEALTH_MAX_AGE_S    上次成功采集 / 发布距今允许的最大秒数（正数）

退出码：0 健康；1 不健康（状态文件不存在 / 读不懂，或太久没有成功采集 / 发布）；2 配置错误。
日志：一行一个 JSON 对象，写到标准错误（`docker inspect` 的健康记录里能看到）。
只依赖标准库；在镜像自带的 Python（3.12 以上）里运行。
"""

from __future__ import annotations

import json
import math
import os
import sys
import time
from collections.abc import Mapping
from typing import NamedTuple

SERVICE = "chain-healthcheck"
ENV_STATUS_PATH = "CHAIN_HEALTH_STATUS_PATH"
ENV_MAX_AGE_S = "CHAIN_HEALTH_MAX_AGE_S"
# 状态文件里要检查的时刻字段（UTC 毫秒）→ 日志里的名字。
CHECKED_FIELDS = (("collected_ms", "collected"), ("published_ms", "published"))
# 只写进日志、不参与判定的读数：覆盖率、权重、内存占用（MB）与近一小时的发布次数。
# 旧版服务的文件里没有后几项，记 null。
REPORTED_FIELDS = (
    "coverage_pct",
    "hl_weight_1h",
    "rss_mb",
    "rss_peak_mb",
    "publish_ok_1h",
    "publish_retry_1h",
    "publish_gave_up_1h",
)
MS_PER_S = 1000.0

EXIT_OK = 0
EXIT_UNHEALTHY = 1
EXIT_CONFIG = 2

LogValue = str | int | float | None


class ConfigError(Exception):
    """环境变量缺失或取值非法。"""


class Config(NamedTuple):
    status_path: str
    max_age_s: float


class StatusError(Exception):
    """状态文件读不到或内容不合法。"""


class Status(NamedTuple):
    """`moments` 是要检查的时刻（毫秒；还没成功过为 None），`reported` 是只写日志的读数。"""

    moments: dict[str, float | None]
    reported: dict[str, float | None]


def log(level: str, event: str, **fields: LogValue) -> None:
    record: dict[str, LogValue] = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "level": level,
        "service": SERVICE,
        "event": event,
        **fields,
    }
    sys.stderr.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")


def load_config(env: Mapping[str, str]) -> Config:
    status_path = env.get(ENV_STATUS_PATH, "").strip()
    if not status_path:
        raise ConfigError("缺少环境变量 " + ENV_STATUS_PATH)
    raw = env.get(ENV_MAX_AGE_S, "").strip()
    if not raw:
        raise ConfigError("缺少环境变量 " + ENV_MAX_AGE_S)
    try:
        max_age_s = float(raw)
    except ValueError:
        raise ConfigError(f"{ENV_MAX_AGE_S} 必须是正数，当前为 {raw}") from None
    if not math.isfinite(max_age_s) or max_age_s <= 0:
        raise ConfigError(f"{ENV_MAX_AGE_S} 必须是正数，当前为 {raw}")
    return Config(status_path=status_path, max_age_s=max_age_s)


def as_number(value: object) -> float | None:
    """JSON 里的数字；其他类型（含布尔）为 None。"""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return value


def read_status(path: str) -> Status:
    """读状态文件。读不到、格式不对、或时刻不是数字时抛 `StatusError`。"""
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError) as exc:
        raise StatusError(f"{type(exc).__name__}: {exc}") from None
    if not isinstance(data, dict):
        raise StatusError("状态文件不是 JSON 对象")
    for field, _name in CHECKED_FIELDS:
        value = data.get(field)
        if value is not None and as_number(value) is None:
            raise StatusError(f"{field} 不是数字: {value!r}")
    return Status(
        moments={field: as_number(data.get(field)) for field, _name in CHECKED_FIELDS},
        reported={field: as_number(data.get(field)) for field in REPORTED_FIELDS},
    )


def check(config: Config, now: float) -> int:
    if not os.path.isfile(config.status_path):
        log("error", "health.status_missing", status_path=config.status_path)
        return EXIT_UNHEALTHY
    try:
        status = read_status(config.status_path)
    except StatusError as exc:
        log("error", "health.status_unreadable", status_path=config.status_path, reason=str(exc))
        return EXIT_UNHEALTHY
    max_age: LogValue = int(config.max_age_s) if config.max_age_s.is_integer() else config.max_age_s
    fields: dict[str, LogValue] = {
        "status_path": config.status_path,
        "max_age_s": max_age,
        **status.reported,
    }
    for field, name in CHECKED_FIELDS:
        moment_ms = status.moments[field]
        if moment_ms is None:
            log("error", "health.never", what=name, **fields)
            return EXIT_UNHEALTHY
        age_s = max(0.0, now - moment_ms / MS_PER_S)
        fields = {**fields, f"{name}_age_s": round(age_s, 1)}
        if age_s > config.max_age_s:
            log("error", "health.stale", what=name, **fields)
            return EXIT_UNHEALTHY
    log("info", "health.ok", **fields)
    return EXIT_OK


def main() -> int:
    try:
        config = load_config(os.environ)
    except ConfigError as exc:
        log("error", "config.invalid", reason=str(exc))
        return EXIT_CONFIG
    return check(config, time.time())


if __name__ == "__main__":
    sys.exit(main())
