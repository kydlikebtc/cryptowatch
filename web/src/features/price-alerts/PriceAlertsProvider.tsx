import { useEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";
import type { ReactNode } from "react";

import { usePrefs } from "../../app/prefsContext.ts";
import { useServices } from "../../app/servicesContext.ts";
import { usePageBackground } from "../../app/usePageBackground.ts";
import { APP_CONFIG } from "../../config.ts";
import type { PriceTick } from "../../contract/index.ts";
import { createLogger } from "../../lib/logger.ts";
import { useAlertOutput } from "../alerts/alertOutputContext.ts";
import { PriceAlertNotice } from "./PriceAlertNotice.tsx";
import { addAlert, clearFired, isFired, markSeen } from "./priceAlertModel.ts";
import type { FiredAlert, PriceAlert } from "./priceAlertModel.ts";
import { PriceAlertsContext } from "./priceAlertsContext.ts";
import type { PriceAlertsApi } from "./priceAlertsContext.ts";
import { PRICE_ALERTS_KEY, createPriceAlertStore } from "./priceAlertStore.ts";
import type { PriceAlertStore } from "./priceAlertStore.ts";
import { planNotes } from "./priceAlertText.ts";
import { watchPriceAlerts } from "./watchPriceAlerts.ts";

const log = createLogger("priceAlerts");
const LIMITS = APP_CONFIG.priceAlerts;

/** 别的标签页改了列表：跟着重读。浏览器只在「别的」标签页里派发这个事件；key 为 null 是整个存储被清空。 */
function useOtherTabs(store: PriceAlertStore): void {
  useEffect(() => {
    const onStorage = (event: StorageEvent): void => {
      if (event.key === null || event.key === PRICE_ALERTS_KEY) store.refresh();
    };
    window.addEventListener("storage", onStorage);
    return () => {
      window.removeEventListener("storage", onStorage);
    };
  }, [store]);
}

/** 盯实时价，到价就提醒。active 为 false（历史回放）时停下。 */
function useWatch(store: PriceAlertStore, active: boolean): void {
  const { priceStore, nowMs } = useServices();
  const { emit } = useAlertOutput();
  const last = useRef<PriceTick | null>(null);
  useEffect(() => {
    if (!active) return undefined;
    const onFired = (fired: readonly FiredAlert[], mine: boolean): void => {
      const fresh = fired.some((alert) => nowMs() - alert.fired.foundMs <= LIMITS.soundMaxLagMs);
      // 声音只有拿着标签页锁的那个会响，所以每个标签页都要请求；通知只由发现的那个弹。
      emit({
        sound: mine || fresh,
        notifications: mine ? planNotes(fired, APP_CONFIG.terminal.symbol, LIMITS.notifyMaxPerBatch) : [],
      });
    };
    const maxGapMs = APP_CONFIG.terminal.price.staleMs;
    return watchPriceAlerts({ alerts: store, prices: priceStore, last, maxGapMs, nowMs, onFired });
  }, [active, emit, nowMs, priceStore, store]);
}

/** 有等着的提醒时登记为价格使用者：推送断开后由兜底轮询接着取价，在哪个页面都一样。 */
function useKeepPrice(needed: boolean): void {
  const { priceFeed } = useServices();
  useEffect(() => (needed ? priceFeed.retain() : undefined), [needed, priceFeed]);
}

/**
 * 从哪一刻开始盯实时价的。退出历史回放（时钟换了）、从休眠里醒来都重新算：
 * 那段时间是页面没在收价，新价马上就到，不能说成停价。
 */
function useWatchedSince(): number {
  const { nowMs, priceStore } = useServices();
  const { wakes } = usePageBackground();
  const [mark, setMark] = useState(() => ({ nowMs, wakes, sinceMs: priceStore.getState().receivedAtMs ?? nowMs() }));
  if (mark.nowMs === nowMs && mark.wakes === wakes) return mark.sinceMs;
  const fresh = { nowMs, wakes, sinceMs: nowMs() };
  setMark(fresh);
  return fresh.sinceMs;
}

function useApi(store: PriceAlertStore, locked: string | null): PriceAlertsApi {
  const { priceStore } = useServices();
  const { alerts, saved } = useSyncExternalStore(store.subscribe, store.getState);
  const watchedSinceMs = useWatchedSince();
  return useMemo(() => {
    const change = (event: string, next: (current: readonly PriceAlert[]) => readonly PriceAlert[]): void => {
      const current = store.refresh();
      const changed = next(current);
      log.info(event, { before: current.length, after: changed.length });
      if (changed !== current) store.save(changed);
    };
    return {
      alerts,
      saved,
      locked,
      watchedSinceMs,
      add: (target, note = null) => {
        if (locked !== null) return "locked";
        const { tick } = priceStore.getState();
        const result = addAlert(store.refresh(), { target, note }, tick, LIMITS);
        log.info("price_alert.add", { target, note, price: tick?.price ?? null, reason: result.ok ? null : result.reason });
        if (!result.ok) return result.reason;
        store.save(result.alerts);
        return null;
      },
      remove: (id) => {
        change("price_alert.remove", (current) => current.filter((alert) => alert.id !== id));
      },
      clearFired: () => {
        change("price_alert.clear_fired", clearFired);
      },
      markSeen: () => {
        change("price_alert.seen", markSeen);
      },
    };
  }, [alerts, locked, priceStore, saved, store, watchedSinceMs]);
}

/**
 * 到价提醒：列表存在本机、几个标签页一致，盯着实时价，到了就响 / 弹通知并在页面上列出来。
 * 放在提醒层里：在哪个页面都工作，单张卡片出错也不影响它。
 */
export function PriceAlertsProvider({ children }: { readonly children: ReactNode }) {
  const { storage } = useServices();
  const { alertsLocked } = usePrefs();
  const [store] = useState(() => createPriceAlertStore(storage));
  const active = alertsLocked === null;
  const api = useApi(store, alertsLocked);
  useOtherTabs(store);
  useWatch(store, active);
  useKeepPrice(active && api.alerts.some((alert) => !isFired(alert)));
  return (
    <PriceAlertsContext value={api}>
      {children}
      <PriceAlertNotice />
    </PriceAlertsContext>
  );
}
