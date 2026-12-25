"""数据源「已中断多久」最早能从哪一轮算起：自己睡着的那段没有人去取，不能算成取不到。

电脑合盖时整个进程停住，醒来（或中途短暂唤醒、网络还没通）那一轮按墙上时钟一减，每个数据源都像
断了几小时。所以与上一轮隔得太久就记下恢复的这一轮，之后各轮都从它与最近一次成功里较晚的算起。
只压住恢复后的第一轮不够：第二轮又会按睡前那次成功报出来。

只在线上用：回放与重建里没有数据源健康。进程重启后从头记起。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from types import MappingProxyType

from common.logging import get_logger
from market.domain import SourceHealth

__all__ = ["AwakeWatch"]

_log = get_logger(__name__)


@dataclass(slots=True)
class AwakeWatch:
    """见模块说明。每轮先调一次 `tick`。

    Attributes:
        limit_ms: 与上一轮相隔超过它才算自己中断过；偶尔有一轮跑得慢不算。
        _since_ms: 最近一次恢复运行的那一轮；这个进程里还没中断过为 None。
        _ahead_ms: 时钟往回校正之前最远走到了哪一刻；没有校正过为 0。
        _old_clock: 认出来的、按旧时钟记下的「最近一次成功」：源 → 那个读数。
    """

    limit_ms: int
    _last_ms: int | None = None
    _since_ms: int | None = None
    _ahead_ms: int = 0
    _old_clock: Mapping[str, int] = field(default_factory=lambda: MappingProxyType({}))

    def tick(self, now_ms: int) -> int | None:
        """记下这一轮，返回中断最早从哪一刻算起；None 表示没有这个下限。

        时钟往回校正过也从这一轮重新算：旧的起点落在未来，要等真实时间追上它才报得出来。
        """
        last_ms, self._last_ms = self._last_ms, now_ms
        if last_ms is None or 0 <= now_ms - last_ms <= self.limit_ms:
            return self._since_ms
        if now_ms < last_ms:
            self._ahead_ms = max(self._ahead_ms, last_ms)  # 连着校正两次，旧读数仍是最早那次的
        self._since_ms = now_ms
        _log.info(
            "p2_health_since_reset", now_ms=now_ms, last_ms=last_ms, gap_ms=now_ms - last_ms,
            limit_ms=self.limit_ms, reason="clock_back" if now_ms < last_ms else "paused",
        )  # fmt: skip
        return now_ms

    def _recognise(self, health: tuple[SourceHealth, ...], now_ms: int) -> None:
        """记下落在未来、又没超出旧时钟走到的地方的读数。

        每轮都认，不只校正那一轮：回补这类来源出了问题才有条目，旧读数可能过很久才冒出来。
        """
        first_ms, last_ms = now_ms + self.limit_ms, self._ahead_ms + self.limit_ms
        found = {
            entry.source: entry.last_ok_ms
            for entry in health
            if entry.last_ok_ms is not None and first_ms < entry.last_ok_ms <= last_ms
        }
        merged = {**self._old_clock, **found}
        if merged == self._old_clock:
            return
        self._old_clock = MappingProxyType(merged)
        _log.info(
            "p2_health_old_clock", now_ms=now_ms, ahead_ms=self._ahead_ms,
            since_ms=self._since_ms, readings=found,
        )  # fmt: skip

    def _is_old(self, entry: SourceHealth) -> bool:
        known_ms = self._old_clock.get(entry.source)
        return known_ms is not None and entry.last_ok_ms == known_ms

    def on_this_clock(
        self, health: tuple[SourceHealth, ...], now_ms: int
    ) -> tuple[SourceHealth, ...]:
        """按旧时钟记下的「最近一次成功」改成从 `tick` 给的起点算起；再成功一次就用新的读数。

        认出之后按读数本身记着，不看它是不是还在未来：真实时间追上之后它仍然是错的，那时放过它，
        这个源会被短暂当成没断，同一次中断又报一遍。

        没校正过的一概不动：一轮跑到一半睡过去、醒来才取到的，成功也会比这一轮晚，那是真的。
        """
        self._recognise(health, now_ms)
        return tuple(
            replace(entry, last_ok_ms=self._since_ms) if self._is_old(entry) else entry
            for entry in health
        )
