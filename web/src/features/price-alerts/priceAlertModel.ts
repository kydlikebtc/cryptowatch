import { z } from "zod";

import type { PriceTick } from "../../contract/index.ts";

/**
 * 到价提醒的纯逻辑：填的价位能不能用、哪条价格触发了哪些提醒、列表怎么增删。
 * 不碰时钟、存储与浏览器接口——价格与状态都由调用方传入传出。
 */

export const NOTE_MAX_CHARS = 40;

/** up = 设的时候价位在现价上方，等涨到；down = 在下方，等跌到。 */
const SideSchema = z.enum(["up", "down"]);
export type AlertSide = z.infer<typeof SideSchema>;

const Ms = z.number().int().nonnegative();
const Price = z.number().positive();

/** 怎么发现的：价格一直连着；中间断过 gapMs；或打开页面时就已经越过。 */
const FoundSchema = z.discriminatedUnion("kind", [
  z.object({ kind: z.literal("live") }),
  z.object({ kind: z.literal("gap"), gapMs: Ms }),
  z.object({ kind: z.literal("opened") }),
]);
export type Found = z.infer<typeof FoundSchema>;

const FiredSchema = z.object({
  /** 触发它的那条价格的行情时刻与价格。 */
  ms: Ms,
  /** 哪一刻发现的：行情可能晚到，别的标签页据此判断这会儿还该不该帮着响。 */
  foundMs: Ms,
  price: Price,
  found: FoundSchema,
  /** 用户点过「知道了」。 */
  seen: z.boolean(),
});
export type Fired = z.infer<typeof FiredSchema>;

export const PriceAlertSchema = z.object({
  id: z.string().min(1),
  target: Price,
  side: SideSchema,
  /** 价位的来历（梯度图条目的名字）；自己填的为 null。 */
  note: z.string().max(NOTE_MAX_CHARS).nullable(),
  /** 设的时候对照的那条价格的行情时刻；只有更新的价格才会触发它。 */
  setMs: Ms,
  /** 触发过就不再判断；还在等为 null。 */
  fired: FiredSchema.nullable(),
});
export type PriceAlert = z.infer<typeof PriceAlertSchema>;

/** 触发过的一条。 */
export type FiredAlert = PriceAlert & { readonly fired: Fired };

export function isFired(alert: PriceAlert): alert is FiredAlert {
  return alert.fired !== null;
}

/** 价位取到 0.1 美元：与页面上显示的价位一致。 */
export function roundTarget(value: number): number {
  return Math.round(value * 10) / 10;
}

/** 把输入框里的文字读成价位；容忍千分位、美元符号与全角数字，读不懂为 null。 */
export function parseTarget(raw: string): number | null {
  const text = raw.normalize("NFKC").replace(/[\s,$]/g, "");
  if (!/^\d+(\.\d+)?$/.test(text)) return null;
  const target = roundTarget(Number(text));
  return Number.isFinite(target) && target > 0 ? target : null;
}

export type RejectReason = "no_price" | "same_price" | "too_far" | "duplicate" | "full";

export interface AlertLimits {
  readonly max: number;
  readonly maxRatio: number;
}

/** 同一价位触发过的那条会被新设的顶替。 */
function withoutFiredAt(alerts: readonly PriceAlert[], target: number): readonly PriceAlert[] {
  return alerts.filter((alert) => !isFired(alert) || alert.target !== target);
}

/** 这个价位现在能不能设；能为 null，不能给原因。 */
export function checkTarget(
  alerts: readonly PriceAlert[],
  target: number,
  price: number | null,
  { max, maxRatio }: AlertLimits,
): RejectReason | null {
  if (price === null) return "no_price";
  if (target === price) return "same_price";
  if (target > price * maxRatio || target < price / maxRatio) return "too_far";
  const kept = withoutFiredAt(alerts, target);
  if (kept.some((alert) => alert.target === target)) return "duplicate";
  return kept.length >= max ? "full" : null;
}

export interface NewAlert {
  readonly target: number;
  readonly note: string | null;
}

export type AddResult =
  | { readonly ok: true; readonly alerts: readonly PriceAlert[] }
  | { readonly ok: false; readonly reason: RejectReason };

/** 加一条提醒，新的排在前面；等涨到还是等跌到由此刻的价格决定。 */
export function addAlert(
  alerts: readonly PriceAlert[],
  { target, note }: NewAlert,
  tick: PriceTick | null,
  limits: AlertLimits,
): AddResult {
  const reason = checkTarget(alerts, target, tick?.price ?? null, limits);
  if (tick === null || reason !== null) return { ok: false, reason: reason ?? "no_price" };
  const side: AlertSide = target > tick.price ? "up" : "down";
  const added: PriceAlert = {
    id: `${side}:${target}:${tick.ts_ms}`,
    target,
    side,
    note: note === null ? null : note.slice(0, NOTE_MAX_CHARS),
    setMs: tick.ts_ms,
    fired: null,
  };
  return { ok: true, alerts: [added, ...withoutFiredAt(alerts, target)] };
}

/** 去掉触发过的，只留还在等的。 */
export function clearFired(alerts: readonly PriceAlert[]): readonly PriceAlert[] {
  return alerts.filter((alert) => !isFired(alert));
}

/** 把触发过的都标成「看过」；没有要标的就原样返回。 */
export function markSeen(alerts: readonly PriceAlert[]): readonly PriceAlert[] {
  if (!alerts.some((alert) => alert.fired?.seen === false)) return alerts;
  return alerts.map((alert) => (isFired(alert) ? { ...alert, fired: { ...alert.fired, seen: true } } : alert));
}

/**
 * 这条价格有没有到达或越过价位。看的是「现在在哪一侧」而不是「刚好穿过」：
 * 断线期间越过的，恢复后的第一个价格就能发现。
 */
export function hasCrossed(alert: PriceAlert, tick: PriceTick): boolean {
  if (isFired(alert) || tick.ts_ms <= alert.setMs) return false;
  return alert.side === "up" ? tick.price >= alert.target : tick.price <= alert.target;
}

/** 前一条价格是什么时候的：没有前一条，就是刚打开页面；隔得太久，就是中间断过。 */
function foundBy(prev: PriceTick | null, tick: PriceTick, maxGapMs: number): Found {
  if (prev === null) return { kind: "opened" };
  const gapMs = tick.ts_ms - prev.ts_ms;
  return gapMs > maxGapMs ? { kind: "gap", gapMs } : { kind: "live" };
}

export interface PriceStep {
  /** 上一条看过的价格；刚打开页面为 null。 */
  readonly prev: PriceTick | null;
  readonly tick: PriceTick;
  readonly maxGapMs: number;
  readonly nowMs: number;
}

/** 用一条新价格推进全部提醒：到价的记下时刻与价格并停用。没有触发的就原样返回同一份。 */
export function fireCrossed(
  alerts: readonly PriceAlert[],
  { prev, tick, maxGapMs, nowMs }: PriceStep,
): readonly PriceAlert[] {
  if (!alerts.some((alert) => hasCrossed(alert, tick))) return alerts;
  const found = foundBy(prev, tick, maxGapMs);
  const fired: Fired = { ms: tick.ts_ms, foundMs: nowMs, price: tick.price, found, seen: false };
  return alerts.map((alert) => (hasCrossed(alert, tick) ? { ...alert, fired } : alert));
}

/** 从 before 到 after 之间刚触发的：原来在等、现在触发了。 */
export function newlyFired(before: readonly PriceAlert[], after: readonly PriceAlert[]): readonly FiredAlert[] {
  const waiting = new Set(before.filter((alert) => !isFired(alert)).map((alert) => alert.id));
  return after.filter(isFired).filter((alert) => waiting.has(alert.id));
}
