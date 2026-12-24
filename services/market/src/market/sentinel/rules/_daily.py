"""两条日度数据规则共用的小工具（纯函数）：数据日的写法、这一天是否已经过完且还不算旧。

数据的「年龄」一律从**数据日结束**（次日 00:00 UTC）算起，不从进程看到它的时刻算起：重启、断网
恢复之后补来的旧数据，不能当成刚发生的事。
"""

from __future__ import annotations

from market.sentinel.macro_facts import DailyValue
from market.sentinel.rules._shared import DAY_MS
from market.timetext import fmt_utc

__all__ = ["age_ms", "day_text"]


def age_ms(point: DailyValue, now_ms: int) -> int:
    """数据日结束后过了多久；负数表示这一天还没过完。"""
    return now_ms - (point.day_ms + DAY_MS)


def day_text(day_ms: int) -> str:
    """数据日。例：12-23（UTC）。"""
    return f"{fmt_utc(day_ms).split(maxsplit=1)[0]}（UTC）"
