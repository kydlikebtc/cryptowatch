"""运行时的调优参数（不是业务阈值：业务阈值在 `chain.rules`，环境变量在 `chain.config`）。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

__all__ = ["DAY_MS", "HOUR_MS", "MINUTE_MS", "STEP5_MS", "S_MS", "Tuning", "floor_to"]

S_MS: Final = 1_000
MINUTE_MS: Final = 60 * S_MS
STEP5_MS: Final = 5 * MINUTE_MS
HOUR_MS: Final = 60 * MINUTE_MS
DAY_MS: Final = 24 * HOUR_MS


def floor_to(ts_ms: int, step_ms: int) -> int:
    """向下取整到 `step_ms` 的整数倍。"""
    return ts_ms - ts_ms % step_ms


@dataclass(frozen=True, slots=True)
class Tuning:
    """调度内部参数；测试里整体替换。

    Attributes:
        publish_budget_ratio, publish_min_budget_s: 发布的截止时刻 = 本轮开始 + 周期 × 比例；
            计算已经超时也至少留这么多秒。到点没发出去的块留给下一轮补发，有更新的就换成更新的。
        publish_late_s: 单独发布的块（批次、清算估算、事后表现）发布时墙钟比它开始算晚了超过这么多
            秒，就当中途被冻住过（多半是主机休眠）：内容照发，`generated_ms` 改填开始算的时刻。
            算这几块要多久与周期无关，所以按秒给：平时零点几秒，实测最慢的一次从零重建（90 天
            历史）19 秒，留六倍余量。再放宽就会漏掉合盖时的短睡：两次短暂唤醒之间多为 4 到 17 分钟。
        block_stale_cycles: 慢车道的块超过多少个周期没更新就不再给梯度与哨兵用。
        batch_max_lag_h: 某所的批次停在当前整点多少小时之前算断更（在场 lot 汇总与小时读数给
            null）。
        tilt_max_periods: 多空统计的最近一点超过自身粒度的多少个周期算停更（分位、z、共识给 null）。
        restart_s: 常驻任务意外结束后隔多久重启。
        flush_interval_s, buffer_max_rows: HL 写缓冲的落库间隔；写库持续失败时每类最多攒多少行。
        big_settle_s: 大额成交的窗口收完后再等多久才求值：一分钟的单元要走完几秒后才产出，断线补推的
            还会更晚。
        moves_settle_ms: 成交到齐的等待：同一毫秒的多笔成交必须一次交给动向判定；轮询结果也等这么久
            再拿来确认动作。
        moves_adopt_ms: 地址刚获得出事件的资格时，往前补多久以内的成交。
        moves_segment_h: 重启后重放成交时每次读多长的历史。
        cohort_max_age_h: 原班成员不再被追踪后，它最后一次的仓位在多久以内还能拿来算剩仓比例
            （冷层 7 天复查一次，这里多留一天）。
        cohort_max_unknown_pct: 原班里不知道现状的占比超过它就不给剩仓比例。
        liq_confirm_attempts, liq_confirm_gap_s: 强平确认的最多尝试次数；首次重查的间隔，之后翻倍。
        liq_confirm_parallel, liq_confirm_event_share: 同时最多查几条；每分钟最多用 `event` 类配额的
            多大一份（桶里过半空闲时不受限）。
        liq_recover_h: 重启后找回多久以内没确认的疑似强平。
        profile_queue_s: 重排待画像名单的间隔。
        prune_first_s, prune_interval_s: 启动后多久第一次清理过期行并折叠旧明细，之后隔多久一次，
            都按墙上时钟。第一次留出半小时：升级后要先数一遍明细行数，核对没有丢数据。连着两个间隔
            没做成会报出来，见 `PruneWatch`。
        cex_repair_interval_s: 隔多久核对一遍 CEX 历史有没有缺口、有就补上。
        cex_poll_limit_s: 一所一轮取数的总时限：一所连不上不许拖住另外两所的计算。
        cex_first_repair_s: 启动后第一次计算之前最多等补历史多久。
        settle_margin_s: 某个整点 / 5 分钟边界的 OI 迟迟不到时，在取数重试用完后再等多久就不等了。
        gap_hold_s: 待推进的区间里缺 1 分钟条时最多等多久（行情服务重启后几分钟内会回补）；等不到就
            照常推进并记下欠账，之后补上了再从零重建。
        taker_ready_s: 整点后多久 OKX 的 1 小时主动买卖量通常已经收全，那时单独取一次；偶尔更晚，
            之后每 5 分钟会重取。
        taker_grace_s: OKX 的 1 小时主动买卖量最晚在整点后多久放弃等待（成交流缺了分钟的小时才等）。
        rebuild_chunk_h: 重建状态时每次读多长的历史。
        price_max_age_min: 最近一根 1 分钟条超过多久视为没有现价。
        cache_tail_min, cache_reload_min: 全景图的缓存每轮重读的尾部长度、整段重读的间隔。
        net_max_lag_min: 全景图主动净量的某条序列比最新的落后多少分钟算停更、整条不参与。
        net_min_cover_pct: 每条参与序列在一列里至少要有这么多比例的分钟，否则该列净量为 null；
            强平泳道用同一个门槛。
        metric_grace_s: 小时读数最晚在整点后多久写；再晚就不是「整点的读数」了。
        metric_lots_grace_s: 批次的小时读数等各所推进到该整点，最多等多久（实测最慢约 7 分半）。
        outcome_giveup_hold_s: 哨兵事后表现里，行情库连续正常多久之后，过期还缺数据的窗口才放弃。
            行情服务停机后重启时最新一根先到、历史随后才补，刚恢复就放弃会丢样本。
            行情服务每小时才检查一次更早的缺口，所以要给它两小时。
        once_budget_weight: `once` 命令最多花多少 HL 权重。
        drain_s, close_step_s: 停机时等在途的一轮多久；每个关闭步骤最多多久。
        notify_restart_s, notify_close_s: 推送任务的重启间隔与停机收尾上限。
        error_chars: 写进健康与日志的错误文本最大长度。
    """

    publish_budget_ratio: float = 0.9
    publish_min_budget_s: float = 10.0
    publish_late_s: float = 120.0
    block_stale_cycles: float = 3.0
    batch_max_lag_h: int = 1
    tilt_max_periods: int = 3
    restart_s: float = 5.0
    flush_interval_s: float = 5.0
    buffer_max_rows: int = 200_000
    big_settle_s: float = 60.0
    moves_settle_ms: int = 2_000
    moves_adopt_ms: int = 600_000
    moves_segment_h: int = 2
    cohort_max_age_h: float = 192.0
    cohort_max_unknown_pct: float = 20.0
    liq_confirm_attempts: int = 5
    liq_confirm_gap_s: float = 60.0
    liq_confirm_parallel: int = 2
    liq_confirm_event_share: float = 0.5
    liq_recover_h: float = 24.0
    profile_queue_s: float = 900.0
    prune_first_s: float = 1_800.0
    prune_interval_s: float = 21_600.0
    cex_repair_interval_s: float = 21_600.0
    cex_poll_limit_s: float = 90.0
    cex_first_repair_s: float = 120.0
    settle_margin_s: float = 60.0
    gap_hold_s: float = 900.0
    taker_ready_s: float = 155.0
    taker_grace_s: float = 600.0
    rebuild_chunk_h: int = 48
    price_max_age_min: int = 10
    cache_tail_min: int = 15
    cache_reload_min: int = 60
    net_max_lag_min: int = 10
    net_min_cover_pct: float = 90.0
    metric_grace_s: float = 300.0
    metric_lots_grace_s: float = 900.0
    outcome_giveup_hold_s: float = 7_200.0
    once_budget_weight: int = 400
    drain_s: float = 8.0
    close_step_s: float = 5.0
    notify_restart_s: float = 5.0
    notify_close_s: float = 12.0
    error_chars: int = 200
