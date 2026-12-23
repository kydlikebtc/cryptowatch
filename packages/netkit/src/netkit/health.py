"""数据源健康统计：记录最近一次成功与各分组的连续失败次数，产出 `SourceHealth` 快照。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from types import MappingProxyType

__all__ = ["DEFAULT_GROUP", "GroupState", "HealthState", "HealthTracker", "SourceHealth"]

DEFAULT_GROUP = "default"
_NO_REQUEST_YET = "尚未发出请求"
_MS_PER_S = 1000


@dataclass(frozen=True, slots=True)
class SourceHealth:
    """一个数据源的健康状态，字段与契约 `contract.DataHealth` 一一对应。

    Attributes:
        source: 数据源名，形如 "binance.rest"、"okx.rest"。
        ok: 最近一轮是否可用。
        last_ok_ms: 最近一次成功请求的时刻，UTC 毫秒；从未成功为 None。
        latency_ms: 最近一次成功请求的耗时，毫秒；未知为 None。
        error: `ok=False` 时的简短原因（不含密钥、不含完整 URL 查询串）；正常为 None。
    """

    source: str
    ok: bool
    last_ok_ms: int | None = None
    latency_ms: int | None = None
    error: str | None = None


@dataclass(frozen=True, slots=True)
class GroupState:
    """一个限流分组（如币安的 fapi / data / spot）的失败统计。"""

    consecutive_failures: int = 0
    last_error: str | None = None


@dataclass(frozen=True, slots=True)
class HealthState:
    """健康统计的不可变状态；每次更新都替换成新实例。"""

    last_ok_ms: int | None = None
    latency_ms: int | None = None
    last_error: str | None = None
    groups: Mapping[str, GroupState] = field(default_factory=lambda: MappingProxyType({}))


class HealthTracker:
    """一个数据源（如 "binance.rest"）的健康统计。

    判定规则（任一条成立即不可用）：
    - 从未成功过（尚未请求或首批请求就失败）。
    - 某个分组的连续失败次数达到 `fail_threshold`。失败按分组各自计数，
      一个分组成功只清零它自己——否则 K 线请求一成功就会掩盖统计端点整组不可用。
    - 给了 `stale_after_ms` 且距最近一次成功已超过它（成功过，但之后的失败没被计到）。

    个别请求抖动不会让前端的健康告警条闪烁；「单个标的不存在」这类 4xx 由调用方决定不计入。
    """

    def __init__(
        self, source: str, *, fail_threshold: int, stale_after_ms: int | None = None
    ) -> None:
        if fail_threshold < 1:
            raise ValueError(f"fail_threshold 必须 ≥ 1: {fail_threshold}")
        if stale_after_ms is not None and stale_after_ms <= 0:
            raise ValueError(f"stale_after_ms 必须为正: {stale_after_ms}")
        self._source = source
        self._fail_threshold = fail_threshold
        self._stale_after_ms = stale_after_ms
        self._state = HealthState()

    def _with_group(self, group: str, value: GroupState) -> Mapping[str, GroupState]:
        return MappingProxyType({**self._state.groups, group: value})

    def record_ok(self, *, now_ms: int, latency_ms: int, group: str = DEFAULT_GROUP) -> None:
        self._state = HealthState(
            last_ok_ms=now_ms,
            latency_ms=latency_ms,
            last_error=None,
            groups=self._with_group(group, GroupState()),
        )

    def record_failure(self, error: str, *, group: str = DEFAULT_GROUP) -> None:
        previous = self._state.groups.get(group, GroupState())
        updated = GroupState(previous.consecutive_failures + 1, error)
        self._state = replace(
            self._state, last_error=error, groups=self._with_group(group, updated)
        )

    def _failing_group(self) -> str | None:
        """连续失败达到阈值的分组里失败最多的那个的说明；没有则为 None。"""
        failing = [
            (state.consecutive_failures, name, state.last_error)
            for name, state in self._state.groups.items()
            if state.consecutive_failures >= self._fail_threshold
        ]
        if not failing:
            return None
        _, name, error = max(failing)
        return error if name == DEFAULT_GROUP else f"{name}: {error}"

    def _stale_reason(self, last_ok_ms: int, now_ms: int | None) -> str | None:
        if now_ms is None or self._stale_after_ms is None:
            return None
        if now_ms - last_ok_ms <= self._stale_after_ms:
            return None
        seconds = self._stale_after_ms // _MS_PER_S
        return self._state.last_error or f"已超过 {seconds} 秒没有成功的请求"

    def snapshot(self, *, now_ms: int | None = None) -> SourceHealth:
        """当前健康快照；给了 `now_ms` 才做「最近一次成功是否过旧」的判断。"""
        state = self._state
        if state.last_ok_ms is None:
            error: str | None = state.last_error or _NO_REQUEST_YET
        else:
            error = self._failing_group() or self._stale_reason(state.last_ok_ms, now_ms)
        return SourceHealth(
            source=self._source,
            ok=error is None,
            last_ok_ms=state.last_ok_ms,
            latency_ms=state.latency_ms,
            error=error,
        )
