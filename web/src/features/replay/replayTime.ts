import { fmtDate, fmtTime } from "../../lib/format.ts";

/** 回放横幅统一用北京时间，不随浏览器时区变。 */
export const BEIJING = "Asia/Shanghai";

function at(ms: number, timeZone?: string): string {
  return `${fmtDate(ms, timeZone)} ${fmtTime(ms, timeZone)}`;
}

/** "YYYY-MM-DD HH:mm"（北京时间）。 */
export function fmtBeijing(ms: number): string {
  return at(ms, BEIJING);
}

/**
 * 横幅写北京时间，卡片里的时刻按本机时区：两者不一样时说清楚，并给出对应的本机时刻。
 * 本机与北京时间一致时返回 null。timeZone 缺省用本机时区。
 */
export function localTimeNote(ms: number, timeZone?: string): string | null {
  const local = at(ms, timeZone);
  return local === fmtBeijing(ms) ? null : `卡片内的时刻按本机时区显示，此刻是本机的 ${local}`;
}
