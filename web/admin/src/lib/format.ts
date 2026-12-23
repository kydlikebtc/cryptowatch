import { DASH } from "../../../src/lib/format.ts";

const KB = 1024;
const MB = KB * KB;
const GB = MB * KB;
const MIN_S = 60;
const HOUR_S = 3600;

export function fmtBytes(bytes: number | null): string {
  if (bytes === null) return DASH;
  if (bytes < KB) return `${bytes} B`;
  if (bytes < MB) return `${(bytes / KB).toFixed(1)} KB`;
  if (bytes < GB) return `${(bytes / MB).toFixed(1)} MB`;
  return `${(bytes / GB).toFixed(2)} GB`;
}

/** 更新周期：秒数 → "60 秒" / "5 分钟" / "8 小时"。 */
export function fmtCadence(seconds: number): string {
  if (seconds < 2 * MIN_S) return `${seconds} 秒`;
  if (seconds < 2 * HOUR_S) return `${Math.round(seconds / MIN_S)} 分钟`;
  return `${Math.round(seconds / HOUR_S)} 小时`;
}

const DAY_MS = 86_400_000;

/** 距到期还有多久。四舍五入到天：刚发的 30 天码要显示 30，而不是 29。 */
export function fmtRemaining(expiresMs: number, nowMs: number): string {
  const left = expiresMs - nowMs;
  if (left <= 0) return "已到期";
  return left < DAY_MS ? "不足 1 天" : `还剩 ${Math.round(left / DAY_MS)} 天`;
}
