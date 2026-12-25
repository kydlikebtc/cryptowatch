"""写进状态文件的运行指标：内存占用与近一小时的发布次数。三个服务共用同一组字段名。

都是只读的参考数，探活不拿它们判断好坏；取不到就是 None，不许因此写不成状态文件。
"""

from __future__ import annotations

from dataclasses import dataclass

from common.process import memory_usage
from publish.counts import HourlyCounts

__all__ = ["Vitals", "read_vitals"]


@dataclass(frozen=True, slots=True, kw_only=True)
class Vitals:
    """字段都有缺省值 None：各服务的状态快照继承它，旧的调用方与旧文件照常能用。

    Attributes:
        rss_mb / rss_peak_mb: 常驻内存的当前值与进程启动以来的峰值，MB。
        publish_ok_1h / publish_retry_1h / publish_gave_up_1h: 口径见 `PublishTotals`；
            只算块，不算每秒一条的实时价。进程重启后从零数起。
    """

    rss_mb: float | None = None
    rss_peak_mb: float | None = None
    publish_ok_1h: int | None = None
    publish_retry_1h: int | None = None
    publish_gave_up_1h: int | None = None


def read_vitals(counts: HourlyCounts | None) -> Vitals:
    """取一份此刻的指标；没有计数器（测试里的假发布器）时次数为 None。"""
    memory = memory_usage()
    totals = None if counts is None else counts.totals()
    return Vitals(
        rss_mb=memory.rss_mb,
        rss_peak_mb=memory.peak_rss_mb,
        publish_ok_1h=None if totals is None else totals.ok,
        publish_retry_1h=None if totals is None else totals.retry,
        publish_gave_up_1h=None if totals is None else totals.gave_up,
    )
