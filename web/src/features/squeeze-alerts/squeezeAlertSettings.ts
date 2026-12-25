import { z } from "zod";

import { StageCodeSchema } from "../../contract/primitives.ts";
import type { StageCode } from "../../contract/index.ts";
import { createLogger } from "../../lib/logger.ts";
import type { PrefsStorage } from "../../lib/prefs.ts";
import { createStore } from "../../lib/store.ts";
import type { ReadableStore } from "../../lib/store.ts";
import { currentSym } from "../squeeze/renamedSyms.ts";
import { SQUEEZE_ALERTS_CONFIG } from "./config.ts";

const log = createLogger("squeezeAlerts.settings");
const { stages: STAGES, defaultStages, watchMax, symMaxChars } = SQUEEZE_ALERTS_CONFIG;

export const SQUEEZE_ALERTS_KEY = "cd.squeeze_alerts.v1";

/** 日志里最多带多少原文。 */
const LOG_RAW_CHARS = 200;

export interface SqueezeAlertSettings {
  /** 总开关，默认关。 */
  readonly on: boolean;
  /** 进入这些阶段时提醒，不分标的。 */
  readonly stages: readonly StageCode[];
  /** 关注的标的代号：换到哪个阶段都提醒。 */
  readonly watch: readonly string[];
}

export const DEFAULT_SETTINGS: SqueezeAlertSettings = { on: false, stages: defaultStages, watch: [] };

const SYM = new RegExp(`^[\\p{L}\\p{N}]{1,${symMaxChars}}$`, "u");
/** 用户常从交易所复制合约全名：BTCUSDT、BTC-USDT-SWAP、BTC/USDT。 */
const CONTRACT_SUFFIX = /[-_/]?USDT(?:[-_.]?(?:SWAP|PERP|P))?$/;
/**
 * 低价币的倍数合约（币安的 1000PEPE、1MBABYDOGE）：数据里的代号已经剥掉倍数，这里不剥就永远对不上，也没有任何提示。
 * 与妖币服务的 normalize_sym 同一口径：后面紧跟文字才剥，1INCH、0G 不受影响。
 */
const MULTIPLIER_PREFIX = /^(?:1000000|1000|1M)(?=\p{L})/u;

/** 把输入整理成数据里用的代号（大写、不带 USDT 与倍数前缀，改过名的换成现名）；不像代号的返回 null。 */
export function parseSym(raw: string): string | null {
  const text = raw.trim().toUpperCase();
  const sym = (text.replace(CONTRACT_SUFFIX, "") || text).replace(MULTIPLIER_PREFIX, "");
  return SYM.test(sym) ? currentSym(sym) : null;
}

const unique = <T>(items: readonly T[]): readonly T[] => [...new Set(items)];

const StoredSchema = z.object({
  on: z.boolean(),
  // 单个读不懂只丢那一个：以后阶段改了名，不该把整份设置清掉。
  stages: z.array(z.unknown()).transform((items) => {
    const known = items.flatMap((item) => StageCodeSchema.safeParse(item).data ?? []);
    return STAGES.filter((code) => known.includes(code));
  }),
  watch: z
    .array(z.unknown())
    .transform((items) => unique(items.flatMap((item) => (typeof item === "string" ? (parseSym(item) ?? []) : []))).slice(0, watchMax)),
});

function parse(raw: string | null): SqueezeAlertSettings {
  if (raw === null) return DEFAULT_SETTINGS;
  try {
    return StoredSchema.parse(JSON.parse(raw));
  } catch {
    log.warn("squeeze_alerts.invalid", { raw: raw.slice(0, LOG_RAW_CHARS) });
    return DEFAULT_SETTINGS;
  }
}

export interface SettingsState {
  readonly settings: SqueezeAlertSettings;
  /** 存进了浏览器；存不进（无痕模式、空间满）时为 false，关掉页面就没了。 */
  readonly saved: boolean;
}

/** 妖币提醒的设置：几个标签页共用 localStorage 里的同一份。 */
export interface SettingsStore extends ReadableStore<SettingsState> {
  /** 重读存储；内容没变时不惊动订阅者。 */
  readonly refresh: () => SqueezeAlertSettings;
  /** 在最新的一份上改：否则一个旧标签页会把别处刚改的又存回去。 */
  readonly update: (change: (current: SqueezeAlertSettings) => SqueezeAlertSettings) => void;
}

export function createSettingsStore(storage: PrefsStorage): SettingsStore {
  const store = createStore<SettingsState>({ settings: DEFAULT_SETTINGS, saved: true });
  /** 上次读到或写入的原文；undefined = 还没读过。 */
  let known: string | null | undefined;
  const refresh = (): SqueezeAlertSettings => {
    // 上一次没存进去：存储里的是旧内容，不能拿它盖掉手上的。
    if (!store.getState().saved) return store.getState().settings;
    try {
      const raw = storage.getItem(SQUEEZE_ALERTS_KEY);
      if (raw === known) return store.getState().settings;
      known = raw;
      const settings = parse(raw);
      store.setState(() => ({ settings, saved: true }));
    } catch (error) {
      log.warn("squeeze_alerts.load_failed", { error });
    }
    return store.getState().settings;
  };
  const write = (settings: SqueezeAlertSettings): boolean => {
    try {
      const raw = JSON.stringify(settings);
      storage.setItem(SQUEEZE_ALERTS_KEY, raw);
      known = raw;
      return true;
    } catch (error) {
      log.warn("squeeze_alerts.save_failed", { error });
      return false;
    }
  };
  refresh();
  return {
    getState: store.getState,
    subscribe: store.subscribe,
    refresh,
    update: (change) => {
      const settings = change(refresh());
      log.info("squeeze_alerts.updated", { on: settings.on, stages: settings.stages, watch: settings.watch.length });
      const saved = write(settings);
      store.setState(() => ({ settings, saved }));
    },
  };
}

export type WatchReject = "invalid" | "duplicate" | "full";

/** 加一个关注的标的；不能加时说明原因。 */
export function addWatch(
  settings: SqueezeAlertSettings,
  raw: string,
): { readonly settings: SqueezeAlertSettings; readonly reject: WatchReject | null } {
  const sym = parseSym(raw);
  const fail = (reject: WatchReject) => ({ settings, reject });
  if (sym === null) return fail("invalid");
  if (settings.watch.includes(sym)) return fail("duplicate");
  if (settings.watch.length >= watchMax) return fail("full");
  return { settings: { ...settings, watch: [...settings.watch, sym] }, reject: null };
}

export function removeWatch(settings: SqueezeAlertSettings, sym: string): SqueezeAlertSettings {
  return { ...settings, watch: settings.watch.filter((item) => item !== sym) };
}

export function toggleStage(settings: SqueezeAlertSettings, code: StageCode): SqueezeAlertSettings {
  const wanted = settings.stages.includes(code)
    ? settings.stages.filter((item) => item !== code)
    : [...settings.stages, code];
  return { ...settings, stages: STAGES.filter((item) => wanted.includes(item)) };
}
