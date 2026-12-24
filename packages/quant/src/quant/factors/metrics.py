"""点序列（`metric`）的唯一清单（P4 规格 2.2 / 3.4）。`quant.factors.spec` 原样转出 `METRICS`。

读写两端都以它为准：`market.p4` 的记录器 / `structure_feed` / 读取器，`research` 的回补与读取器，
以及因子的 `params`。新增序列必须先登记在这里，`params` 里出现没登记的名字会在加载时报错。

`<venue>` 结尾的名字（表里写作 `前缀:venue`）按场所展开；`venues` 列出允许的场所。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final, Literal

__all__ = [
    "BREAKOUT_NONE",
    "BREAKOUT_STATES",
    "METRICS",
    "WAVE_PHASES",
    "MetricSpec",
    "is_registered",
    "metric_spec",
]

MetricKind = Literal["number", "text"]

_PERP: Final = ("binance", "bybit", "okx", "hyperliquid")
_CEX: Final = ("binance", "bybit", "okx")

BREAKOUT_NONE: Final = "none"
BREAKOUT_STATES: Final[tuple[str, ...]] = (
    BREAKOUT_NONE,
    *(
        f"{direction}.{volume}.{window}.{outcome}"
        for direction in ("up", "down")
        for volume in ("hot", "warm", "thin", "na")
        for window in ("golden", "normal")
        for outcome in ("active", "failed")
    ),
)
"""`p2.breakout4h.state` 的全部取值：`none`（不在破位后流程）或 `方向.量能档.窗口.结局`。

依次取自 `Breakout.dir`、`vol_tag`（null 为 `na`）、`in_golden_window`、`failed`。
"""
WAVE_PHASES: Final[tuple[str, ...]] = (
    "none", "forming", "mature", "breakout", "expansion", "target", "failed",
)  # fmt: skip
"""`p2.wave.phase` 的全部取值：`WavePhase.phase_code`，无阶段为 `none`。"""


@dataclass(frozen=True, slots=True)
class MetricSpec:
    """一条点序列的登记。

    Attributes:
        name: 序列名；按场所展开的这里只写前缀（不含冒号与场所）。
        unit: `value` 的单位，或类别序列的取值说明。
        time_rule: `ts_ms` 与 `avail_ms` 的约定。
        live: 线上来源（`market.p4.reader` 从哪里取）。
        history: 长历史来源（`research`）；None 表示没有、只能从记录之日起积累。
        kind: "number" 只用 `value`；"text" 只用 `text`。
        venues: 非空表示完整序列名是 `name:venue`，且场所只能是这些。
    """

    name: str
    unit: str
    time_rule: str
    live: str
    history: str | None
    kind: MetricKind = "number"
    venues: tuple[str, ...] = ()


_SNAP: Final = "ts = avail = 快照时刻"
_GRID: Final = "ts = avail = 整点；该步缺失则这一格不写"
_FEED: Final = "structure_feed"
_LONG: Final = "长回放"
_CHAIN: Final = "ts = 该 UTC 日起点，avail = 日末 + 3 小时"
_HOURLY: Final = "ts = 整点；读取方负责把 avail 定在这一行真正写下之后；算不出的整点没有点"
_CHAIN_DB: Final = "chain 库的 chain_metric_points（只读）；没接入时一个点都没有"

_SPECS: Final[tuple[MetricSpec, ...]] = (
    MetricSpec("oi_base", "BTC，单边口径（多空只计一边）",
               "ts = avail = 快照时刻；统计接口取周期末", "Store.oi_snaps", "Bybit OI 历史（1h）",
               venues=_PERP),
    MetricSpec("funding_8h_pct", "8 小时等效费率，%",
               "线上 ts = avail = 快照时刻（当前预测费率）；长历史 = 结算时刻（已结算费率）",
               "Store.funding_snaps", "各所已结算费率（代理口径）", venues=_PERP),
    MetricSpec("basis_pct", "标记价 ÷ 本所现货 − 1，%；每 5 分钟抽样一个 1m 收盘",
               "ts = 被抽样 1m 条的开盘时刻，avail = 其收盘时刻（长历史用 15m 条的收盘代替）",
               "Store.close_series（与 P1 基差统计同一套抽样）", "币安标记价与现货 15m K 线",
               venues=("binance",)),
    MetricSpec("dvol", "DVOL，年化 %", "ts = avail = 点的时刻（历史为小时收盘）",
               "Store.dvol_points", "DVOL 历史（1h）"),
    MetricSpec("stable_cap_usd", "稳定币总市值，美元", "ts = 该 UTC 日起点，avail = 日末 + 6 小时",
               "Store.stablecoin_caps", "同源历史"),
    MetricSpec("liq_long_usd", "1 分钟多头被强平额，美元；只含 complete 的桶，真实的 0 照常给出",
               "ts = 分钟起点，avail = 分钟末", "Store.liq_buckets", None,
               venues=("binance", "bybit")),
    MetricSpec("liq_short_usd", "1 分钟空头被强平额，美元；只含 complete 的桶，真实的 0 照常给出",
               "ts = 分钟起点，avail = 分钟末", "Store.liq_buckets", None,
               venues=("binance", "bybit")),
    MetricSpec("opt.gex_usd", "全链净 GEX，美元（块里的 gex_m × 1e6）", _SNAP, "recorder", None),
    MetricSpec("opt.gamma_flip", "Gamma 翻转价，美元", _SNAP, "recorder", None),
    MetricSpec("opt.skew_25d_7d", "25Δ 偏度，同 options 块", _SNAP, "recorder", None),
    MetricSpec("opt.pc_ratio_oi", "持仓 P/C，比值", _SNAP, "recorder", None),
    MetricSpec("opt.maxpain_pull", "同 market.maxpain_pull.pull；为 null 时不写点", _SNAP,
               "recorder", None),
    MetricSpec("ls.top_pos", "大户持仓多空比，多 ÷ 空", "ts = avail = 统计周期末",
               "collectors/lsratio", None, venues=("binance",)),
    MetricSpec("ls.global_acct", "全体账户多空比，多 ÷ 空", "ts = avail = 统计周期末",
               "collectors/lsratio", None, venues=("binance",)),
    MetricSpec("ls.acct", "账户多空比，多 ÷ 空", "ts = avail = 统计周期末",
               "collectors/lsratio", "Bybit 账户多空比历史", venues=("bybit",)),
    MetricSpec("qqq_px", "QQQUSDT 永续 1h 收盘价，美元", "ts = 1h 条开盘时刻，avail = 收盘时刻",
               "Store.bars_htf（symbol=QQQ）/ macro/qqq", "同源 1h K 线",
               venues=("binance", "bybit")),
    MetricSpec("onchain.nrpl_usd", "净实现盈亏，美元 / 日", _CHAIN,
               "macro/bitview", "同源历史（深度未核实）"),
    MetricSpec("onchain.loss_usd", "已实现亏损，美元 / 日，正数", _CHAIN,
               "macro/bitview", None),
    MetricSpec("onchain.cdd", "币天销毁，币·天 / 日", _CHAIN,
               "macro/bitview", "同源历史（深度未核实）"),
    MetricSpec("cal.next_high_ms", "下一个高重要度宏观事件的时刻，UTC 毫秒",
               "ts = avail = 写入时刻；事件过后改写为再下一个", "macro/calendar", None),
    MetricSpec("p2.booster.F_zperp_24h", "z 值", _GRID, _FEED, _LONG),
    MetricSpec("p2.booster.F_zperp_7d", "z 值", _GRID, _FEED, _LONG),
    MetricSpec("p2.booster.F_spot_perp24", "z 值之差（现货 − 永续）", _GRID, _FEED, _LONG),
    MetricSpec("p2.booster.O_dvol_pct", "近 1 年分位，0–100", _GRID, _FEED, _LONG),
    MetricSpec("p2.booster.V_mkt24h", "倍数", _GRID, _FEED, _LONG),
    MetricSpec("p2.range4h.in_range", "1 在箱内、0 无箱体", _GRID, _FEED, _LONG),
    MetricSpec("p2.range4h.pos_pct", "箱内位置，%（可小于 0 或大于 100）；无箱体不写", _GRID, _FEED,
               _LONG),
    MetricSpec("p2.range4h.age_rel", "当前箱龄 ÷ 历史箱体时长中位数，倍数；无箱体不写", _GRID,
               _FEED, _LONG),
    MetricSpec("p2.range4h.edge_dist_atr",
               "现价到箱体上下沿、破位确认位、TP1 / TP2 中最近一个的距离 ÷ 4H ATR14", _GRID,
               _FEED, _LONG),
    MetricSpec("p2.breakout4h.state", "见 BREAKOUT_STATES", _GRID, _FEED, _LONG, kind="text"),
    MetricSpec("p2.wave.phase", "见 WAVE_PHASES", _GRID, _FEED, _LONG, kind="text"),
    MetricSpec("p2.pivot.mid.leg",
               "中级未确认极值的回撤进度 min(1, retrace_atr ÷ need_atr)，候选低点为正、高点为负",
               _GRID, _FEED, _LONG),
    MetricSpec("p2.div.active_dir", "未过期背离的方向：1 看涨、-1 看跌、0 没有", _GRID, _FEED,
               _LONG),
    MetricSpec("p2.trap.net_share", "（被套空单名义 − 被套多单名义）÷ 当前 OI 名义，小数", _GRID,
               _FEED, _LONG),
    MetricSpec("hl.magnet_bias", "清算磁力的偏向，[-1, 1]，正为上方空头待清算额更多", _HOURLY,
               _CHAIN_DB, None),
    MetricSpec("hl.underwater_long_usd", "浮亏多头的名义额，美元", _HOURLY, _CHAIN_DB, None),
    MetricSpec("hl.underwater_short_usd", "浮亏空头的名义额，美元", _HOURLY, _CHAIN_DB, None),
    MetricSpec("hl.smart_net_btc", "常盈利地址群体的净持仓（多 − 空），BTC", _HOURLY, _CHAIN_DB,
               None),
    MetricSpec("hl.whale_net_btc", "鲸群体的净持仓（多 − 空），BTC", _HOURLY, _CHAIN_DB, None),
    MetricSpec("hl.coverage_pct", "被追踪仓位占全市场持仓的比例，%", _HOURLY, _CHAIN_DB, None),
    MetricSpec("cex.lots_long_btc", "该所在场批次的多头数量，BTC", _HOURLY, _CHAIN_DB, None,
               venues=_CEX),
    MetricSpec("cex.lots_short_btc", "该所在场批次的空头数量，BTC", _HOURLY, _CHAIN_DB, None,
               venues=_CEX),
)  # fmt: skip


METRICS: Final[tuple[MetricSpec, ...]] = _SPECS
"""全部点序列，顺序即登记顺序。"""
_BY_NAME: Final = {spec.name: spec for spec in _SPECS}


def metric_spec(metric: str) -> MetricSpec:
    """按完整序列名（含场所后缀）查登记。

    Raises:
        KeyError: 没有登记，或场所不在允许的名单里，或该带场所的没带。
    """
    name, colon, venue = metric.partition(":")
    spec = _BY_NAME.get(name)
    if spec is None or bool(colon) != bool(spec.venues) or (colon and venue not in spec.venues):
        raise KeyError(f"序列未登记: {metric!r}")
    return spec


def is_registered(metric: str) -> bool:
    """完整序列名是否已登记。"""
    try:
        metric_spec(metric)
    except KeyError:
        return False
    return True
