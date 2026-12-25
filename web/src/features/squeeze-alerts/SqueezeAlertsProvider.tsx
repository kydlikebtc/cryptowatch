import { useEffect, useMemo, useState, useSyncExternalStore } from "react";
import type { ReactNode } from "react";

import { useKeepBlocks } from "../../app/extraBlocks.ts";
import { usePrefs } from "../../app/prefsContext.ts";
import { useServices } from "../../app/servicesContext.ts";
import type { SqueezeBlock } from "../../contract/index.ts";
import { createLogger } from "../../lib/logger.ts";
import { useAlertOutput } from "../alerts/alertOutputContext.ts";
import { alertsEnabled } from "../alerts/browserAlerts.ts";
import { createAlertLedger } from "./alertLedger.ts";
import type { AlertLedger } from "./alertLedger.ts";
import { SQUEEZE_ALERTS_KEY, addWatch, createSettingsStore, removeWatch, toggleStage } from "./squeezeAlertSettings.ts";
import type { SettingsStore } from "./squeezeAlertSettings.ts";
import { SqueezeAlertsContext } from "./squeezeAlertsContext.ts";
import type { SqueezeAlertsApi } from "./squeezeAlertsContext.ts";
import { planNotes } from "./squeezeAlertText.ts";
import { pickEntries } from "./stageEntries.ts";
import type { StageEntry } from "./stageEntries.ts";
import { watchSqueeze } from "./watchSqueeze.ts";

const log = createLogger("squeezeAlerts");

/** 开着提醒时，在别的页面、页面在后台时也要继续同步的块。 */
const BLOCKS = ["squeeze"] as const;

/** 别的标签页改了设置：跟着重读。key 为 null 是整个存储被清空。 */
function useOtherTabs(store: SettingsStore): void {
  useEffect(() => {
    const onStorage = (event: StorageEvent): void => {
      if (event.key === null || event.key === SQUEEZE_ALERTS_KEY) store.refresh();
    };
    window.addEventListener("storage", onStorage);
    return () => {
      window.removeEventListener("storage", onStorage);
    };
  }, [store]);
}

/**
 * 有新变化就提醒。关着、两个输出开关都关着、历史回放时整个停下，再开时重新建基线：不补那段时间的。
 * 设置只在提醒的那一刻看：中途改名单不影响「见过哪些」，也就不会把早就发生的拿出来提醒。
 */
function useWatch(store: SettingsStore, active: boolean): void {
  const { blockStore, nowMs, storage } = useServices();
  const { emit } = useAlertOutput();
  const [ledger] = useState<AlertLedger>(() => createAlertLedger(storage, nowMs));
  useEffect(() => {
    if (!active) return undefined;
    let stopped = false;
    const onFresh = (fresh: readonly StageEntry[], block: SqueezeBlock): void => {
      const { settings } = store.getState();
      const picked = pickEntries(fresh, settings);
      if (picked.length === 0) return;
      const deliver = ledger.settle(
        picked.map((entry) => entry.id),
        ({ ring, show }) => {
          // 排队等锁的这一会儿里，用户可能刚关掉提醒或退出登录。
          if (stopped) return { played: false, shown: 0 };
          const toShow = picked.filter((entry) => show.has(entry.id));
          return emit({ sound: ring.size > 0, notifications: planNotes(toShow, block.rules, settings.watch) });
        },
      );
      deliver.catch((error: unknown) => {
        log.error("squeeze_alert.failed", { error });
      });
    };
    const stop = watchSqueeze({ blockStore, nowMs, onFresh });
    return () => {
      stopped = true;
      stop();
    };
  }, [active, blockStore, emit, ledger, nowMs, store]);
}

function useApi(store: SettingsStore, locked: string | null): SqueezeAlertsApi {
  const { settings, saved } = useSyncExternalStore(store.subscribe, store.getState);
  return useMemo(
    () => ({
      settings,
      saved,
      locked,
      setOn: (on) => {
        store.update((current) => ({ ...current, on }));
      },
      toggleStage: (code) => {
        store.update((current) => toggleStage(current, code));
      },
      watch: (raw) => {
        const { settings: next, reject } = addWatch(store.refresh(), raw);
        if (reject === null) store.update(() => next);
        return reject;
      },
      unwatch: (sym) => {
        store.update((current) => removeWatch(current, sym));
      },
    }),
    [locked, saved, settings, store],
  );
}

/**
 * 妖币提醒：标的进入选定阶段、或关注的标的换阶段时，用全站共用的提示音与通知提醒。默认关。
 * 放在提醒层里：在哪个页面都工作，页面在后台时也工作。
 */
export function SqueezeAlertsProvider({ children }: { readonly children: ReactNode }) {
  const { storage } = useServices();
  const { prefs, alertsLocked } = usePrefs();
  const [store] = useState(() => createSettingsStore(storage));
  const api = useApi(store, alertsLocked);
  const active = alertsLocked === null && api.settings.on && alertsEnabled(prefs);
  useOtherTabs(store);
  useWatch(store, active);
  useKeepBlocks("squeeze-alerts", BLOCKS, active);
  return <SqueezeAlertsContext value={api}>{children}</SqueezeAlertsContext>;
}
