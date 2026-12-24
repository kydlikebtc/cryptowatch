import { z } from "zod";

import { APP_CONFIG } from "../../config.ts";
import { createLogger } from "../../lib/logger.ts";
import type { PrefsStorage } from "../../lib/prefs.ts";
import { createStore } from "../../lib/store.ts";
import type { ReadableStore } from "../../lib/store.ts";
import { PriceAlertSchema } from "./priceAlertModel.ts";
import type { PriceAlert } from "./priceAlertModel.ts";

const log = createLogger("priceAlerts.store");

export const PRICE_ALERTS_KEY = "cd.price_alerts.v1";

/** 日志里最多带多少原文。 */
const LOG_RAW_CHARS = 200;

const ListSchema = z.array(z.unknown());

export interface PriceAlertState {
  readonly alerts: readonly PriceAlert[];
  /** 存进了浏览器；存不进（无痕模式、空间满）时为 false，关掉页面就没了。 */
  readonly saved: boolean;
}

/**
 * 到价提醒列表：几个标签页共用 localStorage 里的同一份。
 * 改之前先 refresh 拿最新的一份、在它上面改、再 save——否则一个旧标签页会把别处刚删的又存回来。
 */
export interface PriceAlertStore extends ReadableStore<PriceAlertState> {
  /** 重读存储并返回最新的一份；内容没变时不惊动订阅者。 */
  readonly refresh: () => readonly PriceAlert[];
  readonly save: (alerts: readonly PriceAlert[]) => void;
}

function parseJson(raw: string): unknown {
  try {
    return JSON.parse(raw);
  } catch {
    return undefined;
  }
}

/** 个别条目读不懂只丢那一条；整份读不懂为 null。 */
function parseAlerts(raw: string | null): readonly PriceAlert[] | null {
  if (raw === null) return [];
  const list = ListSchema.safeParse(parseJson(raw));
  if (!list.success) {
    log.warn("price_alerts.invalid", { raw: raw.slice(0, LOG_RAW_CHARS) });
    return null;
  }
  const kept = list.data.flatMap((item) => {
    const parsed = PriceAlertSchema.safeParse(item);
    return parsed.success ? [parsed.data] : [];
  });
  if (kept.length < list.data.length) log.warn("price_alerts.dropped", { total: list.data.length, kept: kept.length });
  return kept.slice(0, APP_CONFIG.priceAlerts.max);
}

export function createPriceAlertStore(storage: PrefsStorage): PriceAlertStore {
  const store = createStore<PriceAlertState>({ alerts: [], saved: true });
  /** 上次读到或写入的原文：没变就不必重新解析。undefined = 还没读过。 */
  let known: string | null | undefined;

  const refresh = (): readonly PriceAlert[] => {
    const current = store.getState();
    // 上一次没存进去：存储里的是旧内容，不能拿它盖掉手上的。
    if (!current.saved) return current.alerts;
    try {
      const raw = storage.getItem(PRICE_ALERTS_KEY);
      if (raw === known) return current.alerts;
      known = raw;
      const alerts = parseAlerts(raw);
      if (alerts !== null) store.setState(() => ({ alerts, saved: true }));
    } catch (error) {
      log.warn("price_alerts.load_failed", { error });
    }
    return store.getState().alerts;
  };

  const write = (alerts: readonly PriceAlert[]): boolean => {
    try {
      const raw = JSON.stringify(alerts);
      storage.setItem(PRICE_ALERTS_KEY, raw);
      known = raw;
      return true;
    } catch (error) {
      log.warn("price_alerts.save_failed", { error, count: alerts.length });
      return false;
    }
  };

  refresh();
  return {
    getState: store.getState,
    subscribe: store.subscribe,
    refresh,
    save: (alerts) => {
      const saved = write(alerts);
      store.setState(() => ({ alerts, saved }));
    },
  };
}
