/** 数字与时间的展示格式。所有函数都是纯函数；空值统一显示 DASH。 */

export const DASH = "—";
/** 负号用真正的减号（U+2212），等宽字体下与加号同宽。 */
const MINUS = "−";

type Num = number | null | undefined;

function isNum(value: Num): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

function group(value: number, digits: number): string {
  return value.toLocaleString("en-US", {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
}

/** 价格：≥100 两位小数，≥1 四位小数，<1 保留 4 位有效数字。 */
export function fmtPrice(value: Num): string {
  if (!isNum(value) || value <= 0) return DASH;
  if (value >= 100) return group(value, 2);
  if (value >= 1) return value.toFixed(4);
  const decimals = Math.min(12, 3 - Math.floor(Math.log10(value)));
  return value.toFixed(decimals);
}

export interface PctOptions {
  readonly digits?: number;
  readonly signed?: boolean;
}

/** 百分数：1.5 → "+1.50%"。 */
export function fmtPct(value: Num, options: PctOptions = {}): string {
  if (!isNum(value)) return DASH;
  const { digits = 2, signed = true } = options;
  const body = Math.abs(value).toFixed(digits);
  if (Number(body) === 0) return `${body}%`;
  if (value < 0) return `${MINUS}${body}%`;
  return `${signed ? "+" : ""}${body}%`;
}

/** 单期资金费率（百分数），三位小数。 */
export function fmtFunding(value: Num): string {
  return fmtPct(value, { digits: 3 });
}

/** 百万美元 → "$412.5M" / "$1.24B" / "$850K"。 */
export function fmtUsdM(millions: Num): string {
  if (!isNum(millions)) return DASH;
  if (millions === 0) return "$0";
  if (millions >= 1000) return `$${(millions / 1000).toFixed(2)}B`;
  if (millions >= 1) return `$${millions.toFixed(1)}M`;
  return `$${(millions * 1000).toFixed(0)}K`;
}

export function fmtRatio(value: Num, digits = 2): string {
  return isNum(value) ? value.toFixed(digits) : DASH;
}

export function fmtInt(value: Num): string {
  return isNum(value) ? group(Math.round(value), 0) : DASH;
}

function dateParts(ms: number, timeZone: string | undefined): Record<string, string> {
  const formatter = new Intl.DateTimeFormat("en-CA", {
    ...(timeZone ? { timeZone } : {}),
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  });
  return Object.fromEntries(formatter.formatToParts(new Date(ms)).map((p) => [p.type, p.value]));
}

/** "HH:mm"；timeZone 缺省用浏览器本地时区。 */
export function fmtTime(ms: Num, timeZone?: string): string {
  if (!isNum(ms)) return DASH;
  const p = dateParts(ms, timeZone);
  return `${p["hour"]}:${p["minute"]}`;
}

/** "MM-DD HH:mm"。 */
export function fmtDateTime(ms: Num, timeZone?: string): string {
  if (!isNum(ms)) return DASH;
  const p = dateParts(ms, timeZone);
  return `${p["month"]}-${p["day"]} ${p["hour"]}:${p["minute"]}`;
}

/** "YYYY-MM-DD"。 */
export function fmtDate(ms: Num, timeZone?: string): string {
  if (!isNum(ms)) return DASH;
  const p = dateParts(ms, timeZone);
  return `${p["year"]}-${p["month"]}-${p["day"]}`;
}

const SECOND = 1000;
const MINUTE = 60 * SECOND;
const HOUR = 60 * MINUTE;
const DAY = 24 * HOUR;
/** 小于这个时长一律显示「刚刚」。 */
const JUST_NOW_MS = 10 * SECOND;

/** 相对时间：传入「距今多少毫秒」。 */
export function fmtAge(ageMs: Num): string {
  if (!isNum(ageMs)) return DASH;
  if (ageMs < JUST_NOW_MS) return "刚刚";
  if (ageMs < MINUTE) return `${Math.floor(ageMs / SECOND)} 秒前`;
  if (ageMs < HOUR) return `${Math.floor(ageMs / MINUTE)} 分钟前`;
  if (ageMs < DAY) return `${Math.floor(ageMs / HOUR)} 小时前`;
  return `${Math.floor(ageMs / DAY)} 天前`;
}

export function fmtDuration(ms: Num): string {
  if (!isNum(ms)) return DASH;
  if (ms < SECOND) return `${Math.round(ms)} 毫秒`;
  if (ms < 2 * MINUTE) return `${(ms / SECOND).toFixed(1)} 秒`;
  return `${Math.floor(ms / MINUTE)} 分 ${Math.round((ms % MINUTE) / SECOND)} 秒`;
}

export type Tone = "up" | "down" | "flat" | "na";

/** 数值的状态色：涨 / 跌 / 平 / 无数据。 */
export function toneOf(value: Num): Tone {
  if (!isNum(value)) return "na";
  if (value > 0) return "up";
  if (value < 0) return "down";
  return "flat";
}
