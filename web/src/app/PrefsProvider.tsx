import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { ReactNode } from "react";

import { createLogger } from "../lib/logger.ts";
import { DEFAULT_PREFS, PREFS_KEY, applyPrefs, loadPrefs, nextScale, readPrefs, savePrefs } from "../lib/prefs.ts";
import type { Prefs, PrefsStorage } from "../lib/prefs.ts";
import { PrefsContext } from "./prefsContext.ts";
import type { PrefsApi } from "./prefsContext.ts";
import { useServices } from "./servicesContext.ts";

const log = createLogger("app.prefs");

type Change = (current: Prefs) => Prefs;

/**
 * 几个标签页共用一份存储：别处改了这里跟着变；自己改之前先取存储里最新的那份，
 * 只动要改的那一项——否则一个旧标签页调一下字号，就会把别处刚关掉的提示音重新存成「开」。
 */
function useSharedPrefs(storage: PrefsStorage): readonly [Prefs, (change: Change) => void] {
  const [prefs, setPrefs] = useState<Prefs>(() => loadPrefs(storage));
  const latest = useRef(prefs);
  /** 上一次没存进去：存储里的是旧值，不能再拿它当准。 */
  const unsaved = useRef(false);

  const adopt = useCallback((next: Prefs) => {
    latest.current = next;
    setPrefs(next);
  }, []);

  const update = useCallback(
    (change: Change) => {
      const base = (unsaved.current ? null : readPrefs(storage)) ?? latest.current;
      const next = change(base);
      unsaved.current = !savePrefs(storage, next);
      adopt(next);
    },
    [adopt, storage],
  );

  useEffect(() => {
    // 浏览器只在「别的」标签页里派发 storage 事件；key 为 null 表示整个存储被清空。
    const onStorage = (event: StorageEvent): void => {
      if (event.key !== null && event.key !== PREFS_KEY) return;
      const next = readPrefs(storage) ?? (event.key === null ? DEFAULT_PREFS : latest.current);
      log.info("prefs.synced", { from: latest.current, to: next });
      unsaved.current = false;
      adopt(next);
    };
    window.addEventListener("storage", onStorage);
    return () => {
      window.removeEventListener("storage", onStorage);
    };
  }, [adopt, storage]);

  return [prefs, update];
}

/** 主题、字号与哨兵提醒开关：存 localStorage、几个标签页保持一致；主题与字号同步到 <html> 的 data 属性。 */
export function PrefsProvider({ children }: { readonly children: ReactNode }) {
  const { storage } = useServices();
  const [prefs, update] = useSharedPrefs(storage);

  useEffect(() => {
    applyPrefs(document.documentElement, prefs);
  }, [prefs]);

  const api = useMemo<PrefsApi>(
    () => ({
      prefs,
      setTheme: (theme) => {
        update((current) => ({ ...current, theme }));
      },
      stepScale: (step) => {
        update((current) => ({ ...current, scale: nextScale(current.scale, step) }));
      },
      setSentinelAlert: (key, on) => {
        update((current) => ({ ...current, [key]: on }));
      },
      alertsLocked: null,
    }),
    [prefs, update],
  );

  return <PrefsContext value={api}>{children}</PrefsContext>;
}
