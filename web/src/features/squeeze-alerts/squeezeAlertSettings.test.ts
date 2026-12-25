import { describe, expect, it, vi } from "vitest";

import { getRecentLogs } from "../../lib/logger.ts";
import { SQUEEZE_ALERTS_CONFIG } from "./config.ts";
import { DEFAULT_SETTINGS, SQUEEZE_ALERTS_KEY, addWatch, createSettingsStore, parseSym, removeWatch, toggleStage } from "./squeezeAlertSettings.ts";

const storage = window.localStorage;
const put = (value: unknown): void => {
  storage.setItem(SQUEEZE_ALERTS_KEY, typeof value === "string" ? value : JSON.stringify(value));
};

describe("parseSym · 用户填的代号", () => {
  it.each([
    [" zeph ", "ZEPH"],
    ["ZEPHUSDT", "ZEPH"],
    ["zeph-usdt-swap", "ZEPH"],
    ["ZEPH/USDT", "ZEPH"],
    ["ZEPHUSDT.P", "ZEPH"],
    // 币安的倍数合约：数据里的代号不带前缀（服务端也剥），留着就永远对不上。
    ["1000PEPE", "PEPE"],
    ["1000PEPEUSDT", "PEPE"],
    ["1000000MOGUSDT", "MOG"],
    ["1MBABYDOGE", "BABYDOGE"],
    // 改过名的合约：数据里用的是现货的代号。
    ["RAYSOL", "RAY"],
    ["raysolusdt", "RAY"],
    ["LUNA2USDT", "LUNA"],
    ["DODOX", "DODO"],
    ["LUNC", "LUNC"],
    ["1000", "1000"],
    ["1INCH", "1INCH"],
    ["0G", "0G"],
    ["4", "4"],
    ["币安人生", "币安人生"],
    ["USDT", "USDT"],
  ])("%s → %s", (raw, sym) => {
    expect(parseSym(raw)).toBe(sym);
  });

  it.each(["", "  ", "A B", "A;B", "X".repeat(SQUEEZE_ALERTS_CONFIG.symMaxChars + 1)])("不像代号：%j", (raw) => {
    expect(parseSym(raw)).toBeNull();
  });
});

describe("设置的存取", () => {
  it("没存过：总开关关着，关注名单是空的", () => {
    expect(createSettingsStore(storage).getState()).toEqual({ settings: DEFAULT_SETTINGS, saved: true });
    expect(DEFAULT_SETTINGS.on).toBe(false);
  });

  it("读不懂整份就退回默认（关）；个别阶段、代号读不懂只丢那一个", () => {
    put("{不是 JSON");
    expect(createSettingsStore(storage).getState().settings).toEqual(DEFAULT_SETTINGS);
    expect(getRecentLogs().some((entry) => entry.event === "squeeze_alerts.invalid")).toBe(true);
    put({ on: true, stages: ["PUMPING", "没有这个阶段", "WATCH", "IGNITE"], watch: ["zeph", 3, "A B", "ZEPH"] });
    expect(createSettingsStore(storage).getState().settings).toEqual({ on: true, stages: ["IGNITE", "PUMPING"], watch: ["ZEPH"] });
  });

  it("以前关注的旧代号换成现在用的；新旧都关注过的只留一个", () => {
    put({ on: true, stages: [], watch: ["RAYSOL", "ZEPH", "RAY", "DODOX"] });
    expect(createSettingsStore(storage).getState().settings.watch).toEqual(["RAY", "ZEPH", "DODO"]);
  });

  it("在最新的一份上改：别的标签页刚加的不会被盖掉", () => {
    const [here, there] = [createSettingsStore(storage), createSettingsStore(storage)];
    there.update((settings) => addWatch(settings, "AAA").settings);
    here.update((settings) => ({ ...settings, on: true }));
    expect(here.getState().settings).toMatchObject({ on: true, watch: ["AAA"] });
    expect(there.getState().settings.on).toBe(false);
    there.refresh();
    expect(there.getState().settings).toMatchObject({ on: true, watch: ["AAA"] });
  });

  it("内容没变时重读不惊动订阅者；整个存储被清空就回到默认", () => {
    const store = createSettingsStore(storage);
    store.update((settings) => ({ ...settings, on: true }));
    const listener = vi.fn();
    store.subscribe(listener);
    store.refresh();
    expect(listener).not.toHaveBeenCalled();
    storage.clear();
    store.refresh();
    expect(store.getState().settings).toEqual(DEFAULT_SETTINGS);
  });

  it("存不进去（无痕模式、空间满）：这次打开期间照样有效，并标明没存上", () => {
    const full = { getItem: () => null, setItem: () => { throw new Error("QuotaExceededError"); } };
    const store = createSettingsStore(full);
    store.update((settings) => ({ ...settings, on: true }));
    expect(store.getState()).toMatchObject({ settings: { on: true }, saved: false });
    store.refresh();
    expect(store.getState().settings.on).toBe(true);
  });

  it("读不了存储也不影响页面", () => {
    const locked = { getItem: () => { throw new Error("SecurityError"); }, setItem: () => undefined };
    expect(createSettingsStore(locked).getState().settings).toEqual(DEFAULT_SETTINGS);
  });
});

describe("改设置", () => {
  it("关注名单：不收重复的、看不懂的、超出上限的", () => {
    const one = addWatch(DEFAULT_SETTINGS, "zephusdt");
    expect(one).toEqual({ settings: { ...DEFAULT_SETTINGS, watch: ["ZEPH"] }, reject: null });
    expect(addWatch(one.settings, "ZEPH").reject).toBe("duplicate");
    expect(addWatch(one.settings, "A B").reject).toBe("invalid");
    const full = { ...DEFAULT_SETTINGS, watch: Array.from({ length: SQUEEZE_ALERTS_CONFIG.watchMax }, (_, i) => `S${i}`) };
    expect(addWatch(full, "ZEPH")).toEqual({ settings: full, reject: "full" });
    expect(removeWatch(one.settings, "ZEPH").watch).toEqual([]);
  });

  it("阶段：点一下加上、再点去掉，顺序固定", () => {
    const added = toggleStage(DEFAULT_SETTINGS, "PUMPING");
    expect(added.stages).toEqual(["STEALTH", "IGNITE", "PUMPING"]);
    expect(toggleStage(added, "STEALTH").stages).toEqual(["IGNITE", "PUMPING"]);
  });
});
