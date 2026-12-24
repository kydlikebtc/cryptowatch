import { createLogger } from "./logger.ts";

const log = createLogger("lib.prefs");

export type Theme = "dark" | "light";
export type Scale = 1 | 2 | 3 | 4;

/** 哨兵新事件的两种提醒方式，都是用户主动打开的开关。 */
export type SentinelAlertKey = "sentinelSound" | "sentinelNotify";

export interface Prefs {
  readonly theme: Theme;
  readonly scale: Scale;
  /** 哨兵新事件提示音，默认关。 */
  readonly sentinelSound: boolean;
  /** 哨兵新事件浏览器通知，默认关；真正弹出还需要浏览器授予通知权限。 */
  readonly sentinelNotify: boolean;
}

export const PREFS_KEY = "cd.prefs.v1";
export const SCALES: readonly Scale[] = [1, 2, 3, 4];
export const DEFAULT_PREFS: Prefs = { theme: "dark", scale: 2, sentinelSound: false, sentinelNotify: false };

interface StoredPrefs {
  readonly theme?: unknown;
  readonly scale?: unknown;
  readonly sentinelSound?: unknown;
  readonly sentinelNotify?: unknown;
}

/** 只依赖 getItem / setItem，方便注入假的存储。 */
export type PrefsStorage = Pick<Storage, "getItem" | "setItem">;

function isTheme(value: unknown): value is Theme {
  return value === "dark" || value === "light";
}

function isScale(value: unknown): value is Scale {
  return typeof value === "number" && (SCALES as readonly number[]).includes(value);
}

/** 存储里现在的偏好；没有存过、读不到或看不懂时为 null，由调用方决定退回什么。 */
export function readPrefs(storage: PrefsStorage): Prefs | null {
  try {
    const raw = storage.getItem(PREFS_KEY);
    if (raw === null) return null;
    const parsed = JSON.parse(raw) as StoredPrefs | null;
    if (parsed && isTheme(parsed.theme) && isScale(parsed.scale)) {
      // 两个提醒开关是后加的：旧版本存下的偏好里没有它们，一律按「关」处理。
      return {
        theme: parsed.theme,
        scale: parsed.scale,
        sentinelSound: parsed.sentinelSound === true,
        sentinelNotify: parsed.sentinelNotify === true,
      };
    }
    log.warn("prefs.invalid", { raw });
  } catch (error) {
    log.warn("prefs.load_failed", { error });
  }
  return null;
}

export function loadPrefs(storage: PrefsStorage): Prefs {
  return readPrefs(storage) ?? DEFAULT_PREFS;
}

/** 返回是否真的存进去了（无痕模式、空间满时存不进）。 */
export function savePrefs(storage: PrefsStorage, prefs: Prefs): boolean {
  try {
    storage.setItem(PREFS_KEY, JSON.stringify(prefs));
    return true;
  } catch (error) {
    log.warn("prefs.save_failed", { error, prefs });
    return false;
  }
}

/** 主题与字号都由根元素的 data 属性驱动，CSS 变量据此切换。 */
export function applyPrefs(root: HTMLElement, prefs: Prefs): void {
  root.dataset["theme"] = prefs.theme;
  root.dataset["scale"] = String(prefs.scale);
}

export function nextScale(current: Scale, step: 1 | -1): Scale {
  const target = current + step;
  return isScale(target) ? target : current;
}
