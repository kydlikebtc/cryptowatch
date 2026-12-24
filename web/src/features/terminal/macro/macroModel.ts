/** 宏观卡的纯函数：数值写法、标签、接下来的事件与倒计时。 */
import type { MacroEvent, MacroItem } from "../../../contract/index.ts";
import { DASH, fmtPrice, toneOf } from "../../../lib/format.ts";
import type { Tone } from "../../../lib/format.ts";
import { fmtMacroValue, fmtUsdMSigned } from "../../../lib/formatMarket.ts";

const CALENDAR_ID = "econ_calendar";
/** 可正可负、正负本身就是信息的条目：带符号并着色。 */
const SIGNED_IDS: ReadonlySet<string> = new Set(["onchain_pnl"]);
const MILLIONS_PER_BN = 1000;

/** 日程一律按北京时间显示。 */
export const MACRO_TIME_ZONE = "Asia/Shanghai";

const MINUTE = 60_000;
const HOUR = 60 * MINUTE;
const DAY = 24 * HOUR;

export interface MacroReading {
  readonly text: string;
  readonly tone: Tone;
}

/** 日历条目：数值由 `events` 实时倒数，不用条目自带的（那是计算节点上次发布时算的）。 */
export function isCalendar(item: MacroItem): boolean {
  return item.id === CALENDAR_ID;
}

/** 条目的主数值。 */
export function macroReading(item: MacroItem): MacroReading {
  const { id, value, unit } = item;
  if (value === null) return { text: DASH, tone: "na" };
  if (unit === "usd_bn" && SIGNED_IDS.has(id)) {
    return { text: fmtUsdMSigned(value * MILLIONS_PER_BN), tone: toneOf(value) };
  }
  if (unit === "usd") return { text: `$${fmtPrice(value)}`, tone: "flat" };
  if (unit === "coin_days_m") return { text: `${value.toFixed(2)} 百万币天`, tone: "flat" };
  return { text: fmtMacroValue(value, unit), tone: "flat" };
}

/** 是否显示「7 日」变化：每日流量类条目没有这一项，改看明细里的合计与分位。 */
export function showsWeekChange(item: MacroItem): boolean {
  return item.change_7d_pct !== null || item.kv.length === 0;
}

/** 原因里写明「未接入」的是不接的条目；其余是已接入但这一轮没拿到数据。 */
export function offTag(reason: string | null): string {
  return reason === null || reason.includes("未接入") ? "未接入" : "暂不可用";
}

/** 还没到的事件，按时刻升序，最多 `limit` 个。 */
export function upcomingEvents(events: readonly MacroEvent[], nowMs: number, limit: number): readonly MacroEvent[] {
  return events
    .filter((event) => event.ts_ms > nowMs)
    .sort((a, b) => a.ts_ms - b.ts_ms)
    .slice(0, limit);
}

/** 接下来 `windowMs` 之内的高重要度事件，按时刻升序。 */
export function nextBigEvents(events: readonly MacroEvent[], nowMs: number, windowMs: number): readonly MacroEvent[] {
  const soon = events.filter((event) => event.importance === "high" && event.ts_ms - nowMs <= windowMs);
  return upcomingEvents(soon, nowMs, soon.length);
}

/** 剩余时间：够一天按「天 + 小时」，够一小时按「小时 + 分」，否则按分钟；一律向下取整。 */
export function fmtCountdown(ms: number): string {
  if (ms < MINUTE) return "不足 1 分钟";
  if (ms < HOUR) return `${Math.floor(ms / MINUTE)} 分钟`;
  if (ms < DAY) return `${Math.floor(ms / HOUR)} 小时 ${Math.floor((ms % HOUR) / MINUTE)} 分`;
  return `${Math.floor(ms / DAY)} 天 ${Math.floor((ms % DAY) / HOUR)} 小时`;
}
