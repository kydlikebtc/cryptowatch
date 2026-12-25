import { useEffect, useState, useSyncExternalStore } from "react";

import { useBlock, useBlocks, useNow } from "../../app/hooks.ts";
import { usePrefs } from "../../app/prefsContext.ts";
import { useServices } from "../../app/servicesContext.ts";
import { APP_CONFIG } from "../../config.ts";
import { confirmedMsOf } from "../../data/blockStore.ts";
import type { BlockStatus, BlocksState } from "../../data/blockStore.ts";
import { priceStalledSince } from "../../data/price.ts";
import { createLogger } from "../../lib/logger.ts";
import { alertsEnabled } from "../alerts/browserAlerts.ts";
import { isFired } from "../price-alerts/priceAlertModel.ts";
import { usePriceAlerts } from "../price-alerts/priceAlertsContext.ts";
import { useReplaying } from "../replay/replayContext.ts";
import { buildHealthAlerts, sortAlerts } from "./health.ts";
import type { HealthAlert } from "./health.ts";
import { priceReminderAlerts, sentinelReminderAlerts, squeezeReminderAlerts } from "./reminderAlerts.ts";
import { unmappedSources } from "./sourceCards.ts";
import { buildTerminalAlerts } from "./terminalAlerts.ts";

const log = createLogger("health.alerts");

function refreshAlert(id: string, label: string, error: string | null): HealthAlert[] {
  if (error === null) return [];
  return [
    { id: `refresh:${id}`, kind: "refresh", level: "warn", title: `${label} · 刷新失败`, detail: error },
  ];
}

/**
 * 妖币数据在展示，但系统状态块还没有任何数据：数据源是否健康此时无从得知，必须说出来，
 * 否则「没有告警」会被当成「一切正常」。两个块都没数据时页面本身会显示暂无数据，不重复。
 */
function coreMissingAlert(hasSqueeze: boolean, coreStatus: BlockStatus, replaying: boolean): HealthAlert[] {
  if (!hasSqueeze || coreStatus !== "no_data") return [];
  return [
    {
      id: "core:missing",
      kind: "source",
      level: "warn",
      title: "系统状态暂不可用",
      detail: replaying
        ? "该时刻没有系统状态的快照，无法确认当时的数据源健康。"
        : "计算节点还没有上报系统状态，无法确认数据源健康，请谨慎参考当前数据。",
    },
  ];
}

/**
 * 开着哨兵提醒而哨兵数据断了。只看正在同步的块：刚恢复提醒、刚退出回放的那一刻，手上还是停取之前的旧数据。
 * 终端页不用它：那里的「数据过期」「读取失败」已经点了哨兵的名。
 */
function useSentinelReminderAlerts(nowMs: number): readonly HealthAlert[] {
  const { syncScope } = useServices();
  const { prefs } = usePrefs();
  const sentinels = useBlock("sentinels");
  const chain = useBlock("chain_sentinels");
  const scope = useSyncExternalStore(syncScope.subscribe, syncScope.getState);
  if (!alertsEnabled(prefs) || !scope.includes("sentinels")) return [];
  return sentinelReminderAlerts({ sentinels, chain_sentinels: chain }, nowMs, APP_CONFIG.health);
}

/**
 * 有等着的到价提醒，而且该判断了。刚有了第一条时（多半是别的标签页设的）本页之前可能没在取价：
 * 给兜底轮询一轮的时间，不拿手上的旧价闪一下。打开页面、切换页面时本来就有的不用等。
 */
function useWaiting(needed: boolean, nowMs: number): boolean {
  const services = useServices();
  const [mark, setMark] = useState({ needed, sinceMs: 0 });
  if (mark.needed !== needed) setMark({ needed, sinceMs: services.nowMs() });
  return needed && nowMs - mark.sinceMs > APP_CONFIG.terminal.price.pollMs;
}

/** 有等着的到价提醒而实时价断了。历史回放里不判断，回放横幅会说明那时不提醒。 */
function usePriceReminderAlerts(nowMs: number): readonly HealthAlert[] {
  const { priceStore } = useServices();
  const { alerts, locked, watchedSinceMs: sinceMs } = usePriceAlerts();
  const waiting = useWaiting(locked === null && alerts.some((alert) => !isFired(alert)), nowMs);
  // 价格约每秒一条；这里只取「从哪一刻起断的」，没断时一直是 null，告警条不会跟着每秒重画。
  const stalledSinceMs = useSyncExternalStore(priceStore.subscribe, () =>
    waiting ? priceStalledSince(priceStore.getState(), { nowMs, sinceMs, limitMs: APP_CONFIG.health.sourceDownMs }) : null,
  );
  return priceReminderAlerts(stalledSinceMs, nowMs);
}

/** 提醒变得不可靠时留一条日志：事后有人说「没收到提醒」，能对上是哪段时间、哪一种。 */
function useReminderLog(reminders: readonly HealthAlert[]): void {
  const ids = reminders.map((alert) => alert.id).join("、");
  useEffect(() => {
    if (ids !== "") log.warn("health.reminder_unreliable", { ids });
  }, [ids]);
}

/** 妖币页要在顶部展示的告警：数据年龄、数据源、刷新失败、公告，以及「提醒可能收不到」。 */
export function useSqueezeAlerts(): readonly HealthAlert[] {
  const squeeze = useBlock("squeeze");
  const core = useBlock("core");
  const replaying = useReplaying();
  const nowMs = useNow(APP_CONFIG.health.tickMs);
  const reminders = [...useSentinelReminderAlerts(nowMs), ...usePriceReminderAlerts(nowMs)];
  useReminderLog(reminders);
  return sortAlerts([
    // 妖币雷达没有旧数据时页面本身会显示错误状态，这里不重复；
    // 系统状态没有自己的页面，读不到就必须在这里说出来，否则健康信息会无声缺失。
    ...refreshAlert("squeeze", "妖币雷达", squeeze.envelope === null ? null : squeeze.error),
    ...refreshAlert("core", "系统状态", core.error),
    ...coreMissingAlert(squeeze.envelope !== null, core.status, replaying),
    ...reminders,
    ...buildHealthAlerts(
      {
        squeeze: squeeze.envelope,
        core: core.envelope,
        nowMs,
        confirmedMs: { squeeze: confirmedMsOf(squeeze), core: confirmedMsOf(core) },
        settling: { squeeze: squeeze.status === "loading", core: core.status === "loading" },
      },
      APP_CONFIG.health,
    ),
  ]);
}

/** 服务端加了新来源而映射表没跟上时，卡片不会标它：留一条日志，方便发现漏登记。 */
function useUnmappedLog(states: BlocksState): void {
  const sources = unmappedSources({
    market: states.market.envelope?.payload.data_health ?? [],
    chain: states.hl_positions.envelope?.payload.data_health ?? [],
  }).join("、");
  useEffect(() => {
    if (sources !== "") log.warn("health.source_unmapped", { sources });
  }, [sources]);
}

/** 终端页要在顶部展示的告警：汇总终端页订阅的块（见 terminalAlerts.ts），加上「到价 / 妖币提醒可能收不到」。 */
export function useTerminalAlerts(): readonly HealthAlert[] {
  const states = useBlocks();
  useUnmappedLog(states);
  const replaying = useReplaying();
  const nowMs = useNow(APP_CONFIG.health.tickMs);
  const { syncScope } = useServices();
  const scope = useSyncExternalStore(syncScope.subscribe, syncScope.getState);
  // 终端页自己不用妖币块：在同步它，就是妖币提醒开着。
  const squeeze = scope.includes("squeeze") ? squeezeReminderAlerts(states.squeeze, nowMs, APP_CONFIG.health) : [];
  const reminders = [...usePriceReminderAlerts(nowMs), ...squeeze];
  useReminderLog(reminders);
  return sortAlerts([...buildTerminalAlerts({ states, nowMs, replaying }, APP_CONFIG.health), ...reminders]);
}
