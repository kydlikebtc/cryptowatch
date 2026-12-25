import { PAGES } from "../../app/pageScope.ts";
import type { HealthFactors } from "../../config.ts";
import type { BlocksState } from "../../data/blockStore.ts";
import { priceStalledText } from "../price-alerts/priceAlertText.ts";
import type { HealthAlert } from "./health.ts";
import { agedList, entryOf, levelOf, reasonList } from "./terminalAlerts.ts";
import type { Entry } from "./terminalAlerts.ts";

/**
 * 提醒开着、来源却断了：提醒停了，顶栏还写着「提醒开」，要在告警条里说出来。
 */

export type SentinelStates = Pick<BlocksState, "sentinels" | "chain_sentinels">;

/**
 * 手上有旧数据而状态是 loading，说明刚恢复提醒、正在对账，上一次的错误先不算。
 * 从没拿到过数据的块每次重试也会回到 loading，错误要一直算，免得说明一闪一闪。
 */
function isFailing({ state }: Entry): boolean {
  return state.error !== null && (state.envelope === null || state.status !== "loading");
}

/** 只是延迟不说（稍慢一点就会一闪一闪）；还没有数据也不说（对应的服务没部署是常态）。 */
function reminderAlert(
  { id, title }: Pick<HealthAlert, "id" | "title">,
  entries: readonly Entry[],
  nowMs: number,
  factors: HealthFactors,
): readonly HealthAlert[] {
  const failing = entries.filter(isFailing);
  const stale = entries.filter((entry) => !failing.includes(entry) && levelOf(entry, nowMs, factors) === "stale");
  if (failing.length + stale.length === 0) return [];
  const parts = [
    ...(stale.length === 0 ? [] : [`很久没有更新：${agedList(stale, nowMs)}`]),
    ...(failing.length === 0 ? [] : [reasonList(failing)]),
  ];
  return [{ id, kind: "age", level: "warn", title, detail: parts.join("；") }];
}

/** 哨兵的两侧只要有一侧读不了或过期，就说明是哪一侧。 */
export function sentinelReminderAlerts(
  states: SentinelStates,
  nowMs: number,
  factors: HealthFactors,
): readonly HealthAlert[] {
  const entries = [entryOf("sentinels", states.sentinels), entryOf("chain_sentinels", states.chain_sentinels)];
  return reminderAlert({ id: "reminder:sentinels", title: "哨兵提醒可能收不到" }, entries, nowMs, factors);
}

/** 妖币提醒开着、人在别的页面时用；妖币页自己已经会说「数据过期」。 */
export function squeezeReminderAlerts(
  state: BlocksState["squeeze"],
  nowMs: number,
  factors: HealthFactors,
): readonly HealthAlert[] {
  const entries = [{ label: PAGES.squeeze.label, state }];
  return reminderAlert({ id: "reminder:squeeze", title: "妖币提醒可能收不到" }, entries, nowMs, factors);
}

/** stalledSinceMs：实时价从哪一刻起没更新（见 priceStalledSince）；没断、或没有等着的到价提醒时传 null。 */
export function priceReminderAlerts(stalledSinceMs: number | null, nowMs: number): readonly HealthAlert[] {
  if (stalledSinceMs === null) return [];
  const detail = priceStalledText(nowMs - stalledSinceMs);
  return [{ id: "reminder:price", kind: "age", level: "warn", title: "到价提醒可能收不到", detail }];
}
