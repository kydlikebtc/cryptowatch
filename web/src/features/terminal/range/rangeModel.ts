import type { DevState, DurationStats, RangeInfo, VolTag } from "../../../contract/index.ts";
import type { PriceFreshness } from "../../../data/price.ts";
import { DASH } from "../../../lib/format.ts";
import { distPct } from "../../../lib/formatMarket.ts";

/**
 * 动态箱体卡的取数与几何：全部是纯函数，输入契约里的 RangeInfo 与现价，输出要画的东西。
 * 箱体怎么识别、阈值是多少都在服务端的结构规则里，这里只做展示层的换算。
 */

/** 与服务端上下文行同一套说法（services/market 的 DEV_STATE_PHRASES）。 */
export const DEV_STATE_TEXT: Readonly<Record<DevState, string>> = {
  outside_high: "现价探出上沿，尚未收盘确认",
  above_vah: "现价在价值区上方",
  inside: "现价在价值区内",
  below_val: "现价在价值区下方",
  outside_low: "现价探出下沿，尚未收盘确认",
};

export const VOL_TAG_TEXT: Readonly<Record<VolTag, string>> = { thin: "缩量", warm: "温和放量", hot: "明显放量" };

/**
 * 箱体与阶段的时长一律按小时写（不换算成天），几个时长并排时才好比较。
 * 向下取整：旁边的状态（黄金窗口 8–24 小时等）按真实值判阈值，服务端的上下文行也是向下取整，
 * 四舍五入会出现「8 小时前」却「不在黄金窗口」这种互相矛盾的读数。
 */
export function fmtBoxHours(hours: number | null): string {
  if (hours === null) return DASH;
  if (hours < 1) return "不足 1 小时";
  return `${Math.floor(hours)} 小时`;
}

/**
 * 能拿来现算位置与距现价的价格：只有实时的才算。价格通道停更（延迟）后最后一笔旧价不再可信，
 * 而 range 块每分钟照常更新——这时宁可退回块里生成时刻的读数。
 */
export function usablePrice(live: { readonly price: number | null; readonly freshness: PriceFreshness }): number | null {
  return live.freshness === "live" ? live.price : null;
}

/** 当前箱体里页面要用到的价位；边沿必有，成交量分布三个价位可能缺。 */
export interface ActiveBox {
  readonly high: number;
  readonly low: number;
  readonly width: number;
  readonly vah: number | null;
  readonly poc: number | null;
  readonly val: number | null;
}

export function activeBox(info: RangeInfo): ActiveBox | null {
  const { high, low } = info;
  if (!info.in_range || high === null || low === null || high <= low) return null;
  return { high, low, width: high - low, vah: info.vah, poc: info.poc, val: info.val };
}

export interface BoxLevel {
  readonly key: "high" | "vah" | "poc" | "val" | "low";
  readonly label: string;
  readonly price: number | null;
  /** 距现价的百分比；缺价位或缺现价为 null。 */
  readonly distPct: number | null;
}

/** 箱体五价位，自上而下。 */
export function boxLevels(box: ActiveBox, price: number | null): readonly BoxLevel[] {
  const rows = [
    { key: "high", label: "上沿", price: box.high },
    { key: "vah", label: "VAH", price: box.vah },
    { key: "poc", label: "POC", price: box.poc },
    { key: "val", label: "VAL", price: box.val },
    { key: "low", label: "下沿", price: box.low },
  ] as const;
  return rows.map((row) => ({ ...row, distPct: distPct(row.price, price) }));
}

export interface BoxPosition {
  /** 现价在箱内的位置（百分数），可小于 0 或大于 100。 */
  readonly pct: number;
  readonly state: DevState | null;
  /** true：按实时价现算；false：块里生成时刻的读数。 */
  readonly live: boolean;
}

function devStateOf(price: number, box: ActiveBox): DevState | null {
  if (price > box.high) return "outside_high";
  if (price < box.low) return "outside_low";
  if (box.vah === null || box.val === null) return null;
  if (price > box.vah) return "above_vah";
  if (price < box.val) return "below_val";
  return "inside";
}

/**
 * 现价在箱内的位置。有实时价时按契约里的定义现算（位置条跟着价格走，不必等下一轮 60 秒的块），
 * 没有实时价（或它已延迟，调用方用 usablePrice 滤掉）时退回块里的读数。
 */
export function boxPosition(info: RangeInfo, box: ActiveBox, livePrice: number | null): BoxPosition | null {
  if (livePrice !== null) {
    return { pct: ((livePrice - box.low) / box.width) * 100, state: devStateOf(livePrice, box), live: true };
  }
  if (info.pos_range_pct === null) return null;
  return { pct: info.pos_range_pct, state: info.dev_state, live: false };
}

export interface BarGeometry {
  /** 以下 x 都是条宽的百分比（0–100）。 */
  readonly boxX0: number;
  readonly boxX1: number;
  readonly midX: number;
  /** 价值区（VAL – VAH）；缺成交量分布为 null。 */
  readonly value: { readonly x0: number; readonly x1: number } | null;
  readonly pocX: number | null;
  /** 现价标记；clamped 表示探出太远、贴在哪一边显示。 */
  readonly marker: { readonly x: number; readonly clamped: "low" | "high" | null } | null;
}

/** 位置条的落点。箱体两侧各留 overflowPct（占箱宽的百分比）画探出箱外的现价。 */
export function barGeometry(box: ActiveBox, position: BoxPosition | null, overflowPct: number): BarGeometry {
  const span = 100 + 2 * overflowPct;
  const xOfPct = (pct: number): number => ((pct + overflowPct) / span) * 100;
  const xOfPrice = (price: number): number => xOfPct(((price - box.low) / box.width) * 100);
  const marker = (pct: number): BarGeometry["marker"] => {
    const x = xOfPct(pct);
    if (x > 100) return { x: 100, clamped: "high" };
    if (x < 0) return { x: 0, clamped: "low" };
    return { x, clamped: null };
  };
  return {
    boxX0: xOfPct(0),
    boxX1: xOfPct(100),
    midX: xOfPct(50),
    value: box.vah === null || box.val === null ? null : { x0: xOfPrice(box.val), x1: xOfPrice(box.vah) },
    pocX: box.poc === null ? null : xOfPrice(box.poc),
    marker: position === null ? null : marker(position.pct),
  };
}

export interface DurationGeometry {
  /** 横轴的右端（小时）。 */
  readonly maxH: number;
  /** 历史最短 – 最长。 */
  readonly band: { readonly x0: number; readonly x1: number };
  readonly medianX: number;
  /** 当前箱体已持续的时间；无箱体为 null。 */
  readonly curX: number | null;
}

/** 持续时间对比条的落点；没有历史样本时不画。 */
export function durationGeometry(stats: DurationStats): DurationGeometry | null {
  const { median_h: median, min_h: min, max_h: max, cur_h: cur } = stats;
  if (stats.n === 0 || median === null || min === null || max === null) return null;
  const maxH = Math.max(max, cur ?? 0);
  if (maxH <= 0) return null;
  const xOf = (hours: number): number => (hours / maxH) * 100;
  return { maxH, band: { x0: xOf(min), x1: xOf(max) }, medianX: xOf(median), curX: cur === null ? null : xOf(cur) };
}

export interface DurationSummary {
  /** 历史分布的一句话。 */
  readonly history: string;
  /** 当前相对中位数；没有当前箱体或缺中位数为 null。 */
  readonly versus: string | null;
  /** 服务端给的结论；样本不足时说明原因；无箱体时为 null。 */
  readonly verdict: string | null;
}

function versusText(vsMedPct: number | null): string | null {
  if (vsMedPct === null) return null;
  if (vsMedPct === 0) return "与历史中位数持平";
  return `比历史中位数${vsMedPct > 0 ? "长" : "短"} ${Math.abs(vsMedPct).toFixed(1)}%`;
}

export function durationSummary(stats: DurationStats): DurationSummary {
  if (stats.n === 0 || stats.median_h === null) {
    return { history: "还没有已结束的箱体可以对比", versus: null, verdict: null };
  }
  const history = `历史 ${stats.n} 个箱体：中位 ${fmtBoxHours(stats.median_h)}，最短 ${fmtBoxHours(stats.min_h)}，最长 ${fmtBoxHours(stats.max_h)}`;
  if (stats.cur_h === null) return { history, versus: null, verdict: null };
  const verdict = stats.verdict ?? `历史样本只有 ${stats.n} 个，暂不下结论`;
  return { history, versus: versusText(stats.vs_med_pct), verdict };
}
