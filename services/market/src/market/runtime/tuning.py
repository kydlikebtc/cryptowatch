"""运行时的调优参数（非业务阈值；业务阈值在 `market.rules`，环境变量在 `market.config`）。

都有保守的默认值，装配处可以整体替换；测试用它把时间预算、回补分片调小。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final

from market.domain import HtfInterval, Venue

__all__ = [
    "DAY_MS",
    "HOUR_MS",
    "HTF_MS",
    "MINUTE_MS",
    "PRIMARY_VENUE",
    "Tuning",
    "floor_minute",
]

MINUTE_MS: Final = 60_000
HOUR_MS: Final = 3_600_000
DAY_MS: Final = 86_400_000
HTF_MS: Final[Mapping[HtfInterval, int]] = MappingProxyType(
    {"1h": HOUR_MS, "4h": 4 * HOUR_MS, "1d": DAY_MS, "1w": 7 * DAY_MS}
)
"""高周期 K 线各周期的长度，毫秒。"""

_MIN_TIMEFRAME_MIN: Final = 15
_HOUR_MIN: Final = 60

PRIMARY_VENUE: Final[Venue] = "binance"
"""现价、ATR / MA55、实时价兜底轮询用的场所（规格：币安 U 本位永续）。"""


def floor_minute(ts_ms: int) -> int:
    """向下取整到整分钟。"""
    return ts_ms - ts_ms % MINUTE_MS


@dataclass(frozen=True, slots=True)
class Tuning:
    """运行时调优参数。

    Attributes:
        collect_budget_ratio: 采集阶段的时间预算 = 主周期 × 该比例；超时的请求被取消并记入健康。
        cycle_budget_ratio: 整轮（采集 + 计算）的时间预算比例；超过后不再开始计算新的块。
        publish_budget_ratio: 发布阶段的截止时刻 = 本轮开始 + 主周期 × 该比例；到点还没发出去的
            信封被丢弃（下一轮会发更新的），保证发布不拖慢下一轮采集。
        publish_min_budget_s: 采集 / 计算已经把时间用完时，发布至少还能用多少秒。
        publish_late_cycles: 发布时墙钟比这一轮开始晚了超过多少个主周期，就当这一轮中途被冻住过
            （多半是主机休眠）：内容照发，`generated_ms` 改填这一轮开始的时刻。
        backfill_interval_s: 常驻模式下隔多久重跑一次回补（已齐的分片只做条数检查）：补上启动时
            失败的分片与运行中超过 `catchup_max_min` 的缺口。
        backfill_retry_s: 一遍没补齐时先隔多久再试，之后每次翻倍，封顶 `backfill_interval_s`。
        catchup_max_min: 每轮增量拉 1m K 线时最多往回补多少分钟；更长的缺口交给 backfill。
        htf_atr_factor: 1h / 4h K 线拉取根数 = `atr_period` × 该倍数（Wilder 平滑需要预热）。
        snap_fresh_cycles: 最新价格快照 / 订单簿超过多少个主周期就视为缺失；高周期 K 线在
            「该有新一根」之后的宽限也用它。
        book_prev_max_cycles: 上一份订单簿与最新一份相隔不超过多少个主周期才用于判断挂单墙
            stable / new（隔得更远说明中间断过，不是「上一轮」）。
        spot_pair_max_skew_s: Coinbase 溢价的两条腿（两所现货价快照）时刻最多相差多少秒；
            超过即不出溢价（溢价只有万分之几，几十秒的价格漂移就能盖过它）。
        options_stale_cycles: 期权链快照超过多少个期权周期就不再出 options 块。
        backfill_chunk_min: 回补分片长度，分钟（也是断点续传的粒度）。
        backfill_max_failures: 单个序列连续失败多少个分片就放弃该序列（其余序列继续）。
        backfill_gap_retry_h: 拉取成功但仍不齐（交易所自己就缺）的分片，隔多少小时才再试一次。
        backfill_gate_days: 首遍先补最近多少天，补完就放行等着历史的计算；`MARKET_BACKFILL_DAYS`
            更长的部分随后在后台补，不耽误出块。63 天盖住「上月」整月的成交量分布（最多 62 天）与
            30 日基差统计；更早的只有 12 周裸 POC 要用，晚到只是那个因子晚一点有值。
        backfill_flow_only_days: 1m 条只供持仓归因的场所（币安币本位）补多少天。
        oi_seed_recent_h / oi_seed_days: 未平仓量历史回补的范围：最近多少小时按 5 分钟粒度、
            更早直到多少天按 1 小时粒度。
        oi_seed_near_s: 某个网格时刻前后这么多秒内已有快照，就不算断档。
        oi_seed_margin_points: 拉断档时两头各多取几个点，好与实时快照比对口径。
        oi_seed_max_dev_pct: 与时间最接近的实时快照相差超过这个百分比，这一家整批不写。
        oi_seed_pair_s: 比对的两点相隔在这么多秒以内，对不上才断定是口径不同（之后按
            `backfill_gap_retry_h` 歇着）；隔得更远可能只是持仓真的变了，下一遍再比。
        oi_seed_publish_lag_min: 交易所发布历史点最多滞后多久；更新的点没拿到不算「没有」。
            最近的实时快照比这还远就无从比对，也不写。
        stream_restart_s: 成交流 / 价格流迭代意外结束后隔多久重启。
        pending_buckets_max: 落库失败时最多在内存里留多少个成交流桶等待重试。
        error_chars: 写进健康与日志的错误文本最大长度。
        p2_enabled: 是否接入 P2（结构引擎、哨兵、推送）；关掉后与 P1 行为完全一致。
        p2_step_min: 状态重建 / 停机补算 / 历史回放的步长，分钟（须整除 60，且不大于最小的
            聚合周期 15 分钟，这样每根 K 线收盘都有自己的一步）。
        p2_catchup_gap_min: 重启后从上次推进到的时刻逐步补算；补算出的事件里，早于「当前时刻 −
            这么多分钟」的只落库并标成 backfilled、不外推，更近的照常推送（短暂重启不丢告警）。
        p2_rebuild_retry_s: 重建失败后隔多久再试。
        p2_pause_min: 线上隔了超过这么多分钟（且超过 3 个主周期）没有推进，就当中间断过档（多半
            是主机休眠）：线上照常出块，另外从断档之前逐步补算过来（见 `p2.ledger`）。要小于
            面板整点值的写入时限（7 分钟）。
        p2_refill_wait_min: 断档之后先回补一遍再补算，最多等它这么多分钟；有一家交易所连不上时
            一遍要拖很久，等到头就用手上的数据补算。
        p2_history_grow_min: 库里最早的 1m 条比重建时所见的早出这么多分钟，就说明后台回补填进了
            更早的历史，需要从零重建。
        p2_history_settle_s: 最早的 1m 条时刻稳定这么久（回补告一段落）才触发上面的重建。
        p2_history_audit_s: 隔多久点一次「游标之前的 1m 条数」：比状态算出来时多，说明回补在
            游标之前填进了当时缺的 K 线，同样要从零重建（停稳的判断与上一条共用）。
        bar_reread_min: 1m 条缓存每轮重读最近多少根（买卖量可能晚于 K 线才由成交桶补上或修订；
            要盖住成交流的修订期外加一轮主循环）。
        p2_htf_1d_limit / p2_htf_1w_limit: 为中 / 大级拐点保有的日线 / 周线根数。
        p2_price_fresh_min: 补算 / 回放里用「最近一根已收盘 1m 条的收盘价」作现价，超过这么多
            分钟没有新条就算没有现价。
        p2_side_window_days: 现货等只有 P2 用的 1m 序列每轮读多少天（最长的基线是 30 天）。
        p2_history_dvol_stale_h: 补算 / 回放里最新 DVOL 点超过这么多小时算没有（历史多为日度点）。
        dvol_history_interval_s: 隔多久重拉一次 DVOL 历史（日度序列，一天一次足够）。
        notify_close_s: 停机时等推送队列发完的最长秒数。
        notify_restart_s: 推送后台任务意外结束后隔多久重启。
    """

    collect_budget_ratio: float = 0.5
    cycle_budget_ratio: float = 0.9
    publish_budget_ratio: float = 0.95
    publish_min_budget_s: float = 2.0
    publish_late_cycles: float = 2.0
    backfill_interval_s: float = 3600.0
    backfill_retry_s: float = 60.0
    catchup_max_min: int = 1440
    htf_atr_factor: int = 10
    snap_fresh_cycles: float = 3.0
    book_prev_max_cycles: float = 2.5
    spot_pair_max_skew_s: float = 15.0
    options_stale_cycles: float = 3.0
    backfill_chunk_min: int = 1440
    backfill_max_failures: int = 3
    backfill_gap_retry_h: float = 24.0
    backfill_gate_days: int = 63
    backfill_flow_only_days: int = 2
    oi_seed_recent_h: float = 25.0
    oi_seed_days: int = 31
    oi_seed_near_s: float = 150.0
    oi_seed_margin_points: int = 12
    oi_seed_max_dev_pct: float = 1.0
    oi_seed_pair_s: float = 120.0
    oi_seed_publish_lag_min: float = 15.0
    stream_restart_s: float = 5.0
    pending_buckets_max: int = 1440
    error_chars: int = 200
    p2_enabled: bool = True
    p2_step_min: int = 15
    p2_catchup_gap_min: int = 30
    p2_rebuild_retry_s: float = 600.0
    p2_pause_min: int = 3
    p2_refill_wait_min: int = 10
    p2_history_grow_min: int = 1440
    p2_history_settle_s: float = 300.0
    p2_history_audit_s: float = 60.0
    bar_reread_min: int = 5
    p2_htf_1d_limit: int = 400
    p2_htf_1w_limit: int = 200
    p2_price_fresh_min: int = 5
    p2_side_window_days: int = 45
    p2_history_dvol_stale_h: float = 26.0
    dvol_history_interval_s: float = 86_400.0
    notify_close_s: float = 10.0
    notify_restart_s: float = 5.0

    def __post_init__(self) -> None:
        if not 0 < self.collect_budget_ratio <= self.cycle_budget_ratio:
            raise ValueError("需要 0 < collect_budget_ratio ≤ cycle_budget_ratio")
        if not self.cycle_budget_ratio <= self.publish_budget_ratio <= 1:
            raise ValueError("需要 cycle_budget_ratio ≤ publish_budget_ratio ≤ 1")
        seconds = (
            self.publish_min_budget_s,
            self.backfill_interval_s,
            self.backfill_retry_s,
            self.backfill_gap_retry_h,
        )
        if min(seconds) <= 0:
            raise ValueError(
                "publish_min_budget_s、backfill_interval_s、backfill_retry_s 与 "
                "backfill_gap_retry_h 必须为正"
            )
        positives = (
            self.catchup_max_min,
            self.htf_atr_factor,
            self.backfill_chunk_min,
            self.backfill_max_failures,
            self.backfill_gate_days,
            self.backfill_flow_only_days,
            self.pending_buckets_max,
            self.error_chars,
        )
        if min(positives) <= 0:
            raise ValueError("Tuning 的整数参数必须为正")
        if self.book_prev_max_cycles <= 0 or self.spot_pair_max_skew_s <= 0:
            raise ValueError("book_prev_max_cycles 与 spot_pair_max_skew_s 必须为正")
        if self.publish_late_cycles <= 0:
            raise ValueError("publish_late_cycles 必须为正")
        self._check_oi_seed()
        self._check_p2()

    def _check_oi_seed(self) -> None:
        positives = (
            self.oi_seed_recent_h,
            self.oi_seed_days,
            self.oi_seed_near_s,
            self.oi_seed_margin_points,
            self.oi_seed_max_dev_pct,
            self.oi_seed_pair_s,
            self.oi_seed_publish_lag_min,
        )
        if min(positives) <= 0:
            raise ValueError("Tuning 的 oi_seed_* 参数必须为正")

    def _check_p2(self) -> None:
        if not 0 < self.p2_step_min <= _MIN_TIMEFRAME_MIN or _HOUR_MIN % self.p2_step_min:
            raise ValueError("p2_step_min 必须整除 60 且不大于 15")
        p2_positives = (
            self.p2_catchup_gap_min,
            self.p2_rebuild_retry_s,
            self.p2_pause_min,
            self.p2_refill_wait_min,
            self.p2_history_grow_min,
            self.p2_history_settle_s,
            self.p2_history_audit_s,
            self.bar_reread_min,
            self.p2_htf_1d_limit,
            self.p2_htf_1w_limit,
            self.p2_price_fresh_min,
            self.p2_side_window_days,
            self.p2_history_dvol_stale_h,
            self.dvol_history_interval_s,
            self.notify_close_s,
            self.notify_restart_s,
        )
        if min(p2_positives) <= 0:
            raise ValueError("Tuning 的 P2 参数必须为正")
