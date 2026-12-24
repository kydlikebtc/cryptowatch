import { APP_CONFIG } from "../../config.ts";
import { fmtDateTime, fmtPrice } from "../../lib/format.ts";
import { fmtLevel } from "../../lib/formatMarket.ts";
import type { AlertNote } from "../alerts/browserAlerts.ts";
import type { AlertSide, Fired, FiredAlert, Found, PriceAlert, RejectReason } from "./priceAlertModel.ts";
import type { AddOutcome } from "./priceAlertsContext.ts";

/** 到价提醒的展示文字。全部是纯函数。 */

const SIDE_TEXT: Readonly<Record<AlertSide, string>> = { up: "涨到", down: "跌到" };

/** 填的价位不能用时告诉用户的话。 */
export const REJECT_TEXT: Readonly<Record<RejectReason, string>> = {
  no_price: "还没收到实时价，暂时不知道该等涨还是等跌，稍后再设。",
  same_price: "现在就是这个价，换一个价位。",
  too_far: "离现价太远，检查一下是不是多打或少打了一位。",
  duplicate: "这个价位已经设过了。",
  full: `已经有 ${APP_CONFIG.priceAlerts.max} 条，先删掉几条。`,
};

/** 没设成的原因；设成了、或回放中（入口本来就停用）为 null。 */
export function rejectText(outcome: AddOutcome): string | null {
  return outcome === null || outcome === "locked" ? null : REJECT_TEXT[outcome];
}

/** 「只在页面打开时工作」：每个能设提醒的地方都要写明。 */
export const PAGE_ONLY_TEXT = "只在本站页面打开时工作";

/** 两个开关都关着时，到价只剩页面上的提示。 */
export const QUIET_TEXT = "提示音和浏览器通知都关着，到价时只在页面右下角显示。";

export function targetText({ side, target }: Pick<PriceAlert, "side" | "target">): string {
  return `${SIDE_TEXT[side]} ${fmtLevel(target)}`;
}

export function firedText({ ms, price }: Pick<Fired, "ms" | "price">): string {
  return `${fmtDateTime(ms)} 触发，当时 ${fmtPrice(price)}`;
}

const SECOND = 1000;
const MINUTE = 60 * SECOND;
const HOUR = 60 * MINUTE;
const DAY = 24 * HOUR;

function spanText(ms: number): string {
  if (ms < MINUTE) return `${Math.floor(ms / SECOND)} 秒`;
  if (ms < HOUR) return `${Math.floor(ms / MINUTE)} 分钟`;
  if (ms < DAY) return `${Math.floor(ms / HOUR)} 小时`;
  return `${Math.floor(ms / DAY)} 天`;
}

/** 实时价断了这么久时，对等着的到价提醒意味着什么。 */
export function priceStalledText(ms: number): string {
  return `实时价已经 ${spanText(ms)}没有更新，恢复之前到价不会提醒。`;
}

/** 不是当场发现的要注明：越过的时刻其实更早。当场发现的为 null。 */
export function foundText(found: Found): string | null {
  if (found.kind === "live") return null;
  if (found.kind === "opened") return "打开页面时已经越过";
  return `中间有 ${spanText(found.gapMs)}没收到价格，恢复时已经越过`;
}

function noteOf(alert: FiredAlert, symbol: string): AlertNote {
  const lines = [firedText(alert.fired), alert.note, foundText(alert.fired.found)];
  return {
    title: `到价提醒 · ${symbol} ${targetText(alert)}`,
    body: lines.filter((line) => line !== null).join("\n"),
    tag: `price-alert:${alert.id}`,
  };
}

/** 一次到价该弹哪些浏览器通知；太多时后面的合成一条。 */
export function planNotes(fired: readonly FiredAlert[], symbol: string, max: number): readonly AlertNote[] {
  const shown = fired.slice(0, max).map((alert) => noteOf(alert, symbol));
  const rest = fired.length - shown.length;
  if (rest === 0) return shown;
  return [...shown, { title: "到价提醒", body: `另有 ${rest} 条也到价了，回到页面查看`, tag: "price-alert:more" }];
}
