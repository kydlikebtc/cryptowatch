import { useEffect, useMemo, useState } from "react";
import type { ReactNode } from "react";

import { applyPrefs, loadPrefs, nextScale, savePrefs } from "../lib/prefs.ts";
import type { Prefs } from "../lib/prefs.ts";
import { PrefsContext } from "./prefsContext.ts";
import type { PrefsApi } from "./prefsContext.ts";
import { useServices } from "./servicesContext.ts";

/** 主题、字号与哨兵提醒开关：存 localStorage；主题与字号同步到 <html> 的 data 属性。 */
export function PrefsProvider({ children }: { readonly children: ReactNode }) {
  const { storage } = useServices();
  const [prefs, setPrefs] = useState<Prefs>(() => loadPrefs(storage));

  useEffect(() => {
    applyPrefs(document.documentElement, prefs);
  }, [prefs]);

  const api = useMemo<PrefsApi>(() => {
    const update = (change: (current: Prefs) => Prefs): void => {
      setPrefs((current) => {
        const next = change(current);
        savePrefs(storage, next);
        return next;
      });
    };
    return {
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
    };
  }, [prefs, storage]);

  return <PrefsContext value={api}>{children}</PrefsContext>;
}
