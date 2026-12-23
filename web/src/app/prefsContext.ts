import { createContext, use } from "react";

import type { Prefs, SentinelAlertKey, Theme } from "../lib/prefs.ts";

export interface PrefsApi {
  readonly prefs: Prefs;
  readonly setTheme: (theme: Theme) => void;
  /** 字号放大（+1）或缩小（−1）一档。 */
  readonly stepScale: (step: 1 | -1) => void;
  /** 打开 / 关闭哨兵新事件的提示音或浏览器通知（只改偏好，权限由调用方先处理）。 */
  readonly setSentinelAlert: (key: SentinelAlertKey, on: boolean) => void;
  /** 哨兵提醒的开关暂时不能动的原因（可直接展示）；正常为 null。历史回放期间不提醒，也不该试听或要授权。 */
  readonly alertsLocked: string | null;
}

export const PrefsContext = createContext<PrefsApi | null>(null);

export function usePrefs(): PrefsApi {
  const api = use(PrefsContext);
  if (!api) throw new Error("usePrefs 必须在 PrefsProvider 内使用");
  return api;
}
