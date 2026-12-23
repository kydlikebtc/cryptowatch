/** BTC 终端页用到的展示格式（价位、币数量、带符号数值）。全部是纯函数。 */
import { DASH } from "./format.ts";

/** 需要积累历史才能算出来的字段，在数据不足时的占位文案。 */
export const ACCUMULATING = "积累中";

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

function sign(value: number, signed: boolean, isZero: boolean): string {
  if (isZero) return "";
  if (value < 0) return MINUS;
  return signed ? "+" : "";
}

/** 价位：整数不带小数（97,000），否则一位小数（97,412.5）。 */
export function fmtLevel(value: Num): string {
  if (!isNum(value) || value <= 0) return DASH;
  return group(value, Number.isInteger(value) ? 0 : 1);
}

function btcBody(abs: number): string {
  if (abs >= 1_000_000) return `${(abs / 1_000_000).toFixed(2)}M`;
  if (abs >= 10_000) return `${(abs / 1_000).toFixed(1)}K`;
  if (abs >= 100) return group(Math.round(abs), 0);
  return abs.toFixed(1);
}

/** 币数量：按量级缩写；signed 时正数带加号。 */
export function fmtBtc(value: Num, options: { readonly signed?: boolean } = {}): string {
  if (!isNum(value)) return DASH;
  const body = btcBody(Math.abs(value));
  return `${sign(value, options.signed === true, Number(body) === 0)}${body}`;
}

/** 带符号的小数（百分点变化、倍数等）；四舍五入后为零时不带符号。 */
export function fmtSigned(value: Num, digits: number): string {
  if (!isNum(value)) return DASH;
  const body = Math.abs(value).toFixed(digits);
  return `${sign(value, true, Number(body) === 0)}${body}`;
}

/** 美元差值，带符号：+$18.4 / −$3.0。 */
export function fmtUsdSigned(value: Num, digits = 1): string {
  if (!isNum(value)) return DASH;
  const body = Math.abs(value).toFixed(digits);
  return `${sign(value, true, Number(body) === 0)}$${body}`;
}

/** 百万美元，带符号：+$33.0M / −$4.2M / −$1.24B。 */
export function fmtUsdMSigned(millions: Num): string {
  if (!isNum(millions)) return DASH;
  if (millions === 0) return "$0";
  const abs = Math.abs(millions);
  const body =
    abs >= 1000 ? `${(abs / 1000).toFixed(2)}B` : abs >= 1 ? `${abs.toFixed(1)}M` : `${(abs * 1000).toFixed(0)}K`;
  return `${millions < 0 ? MINUS : "+"}$${body}`;
}

const HOURS_AS_DAYS_FROM = 72;

/** 剩余时间：不足三天按小时，否则按天。 */
export function fmtHours(hours: Num): string {
  if (!isNum(hours)) return DASH;
  if (hours < 1) return "不足 1 小时";
  if (hours < HOURS_AS_DAYS_FROM) return `${Math.round(hours)} 小时`;
  return `${(hours / 24).toFixed(1)} 天`;
}

/** 交割日 "2026-12-25" → "12-25"。 */
export function fmtExpiry(expiry: string | null | undefined): string {
  if (expiry === null || expiry === undefined) return DASH;
  const match = /^\d{4}-(\d{2}-\d{2})$/.exec(expiry);
  return match?.[1] ?? expiry;
}

/** 宏观条目的值：按 unit 换成习惯写法；不认识的单位原样跟在数值后面。 */
export function fmtMacroValue(value: Num, unit: string | null): string {
  if (!isNum(value)) return DASH;
  if (unit === "usd_bn") return `$${group(value, 2)}B`;
  if (unit === "usd_m") return `$${group(value, 1)}M`;
  if (unit === "pct") return `${value.toFixed(2)}%`;
  return unit === null ? group(value, 2) : `${group(value, 2)} ${unit}`;
}

/** 目标价相对现价的百分比；任一缺失返回 null。 */
export function distPct(target: Num, price: Num): number | null {
  if (!isNum(target) || !isNum(price) || price <= 0) return null;
  return (target / price - 1) * 100;
}

/** 需要积累历史的字段：有值就格式化，空值显示「积累中」。 */
export function orAccumulating(value: number | null, format: (value: number) => string): string {
  return value === null ? ACCUMULATING : format(value);
}
