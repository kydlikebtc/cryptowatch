import { beforeEach, describe, expect, it, vi } from "vitest";

import { APP_CONFIG } from "../../config.ts";
import { setLogSink } from "../../lib/logger.ts";
import type { PriceAlert } from "./priceAlertModel.ts";
import { PRICE_ALERTS_KEY, createPriceAlertStore } from "./priceAlertStore.ts";

const alertAt = (target: number): PriceAlert => ({
  id: `a${target}`,
  target,
  side: "up",
  note: null,
  setMs: 1_797_674_400_000,
  fired: null,
});
const put = (value: unknown): void => {
  window.localStorage.setItem(PRICE_ALERTS_KEY, typeof value === "string" ? value : JSON.stringify(value));
};
const stored = (): unknown => JSON.parse(window.localStorage.getItem(PRICE_ALERTS_KEY) ?? "null");

describe("到价提醒的存储", () => {
  const events: string[] = [];
  beforeEach(() => {
    events.length = 0;
    setLogSink((entry) => events.push(entry.event));
  });

  it("键名带版本号；保存后别的标签页重读就看得到", () => {
    expect(PRICE_ALERTS_KEY).toBe("cd.price_alerts.v1");
    const here = createPriceAlertStore(window.localStorage);
    const there = createPriceAlertStore(window.localStorage);
    expect(here.getState()).toEqual({ alerts: [], saved: true });
    here.save([alertAt(1)]);
    expect(stored()).toEqual([alertAt(1)]);
    expect(there.getState().alerts).toEqual([]);
    expect(there.refresh()).toEqual([alertAt(1)]);
    expect(there.getState().alerts).toEqual([alertAt(1)]);
  });

  it("存储没变时重读不惊动订阅者", () => {
    put([alertAt(1)]);
    const store = createPriceAlertStore(window.localStorage);
    const listener = vi.fn();
    store.subscribe(listener);
    const before = store.getState();
    store.refresh();
    expect(store.getState()).toBe(before);
    expect(listener).not.toHaveBeenCalled();
  });

  it("整个存储被清空后重读：列表也清空", () => {
    put([alertAt(1)]);
    const store = createPriceAlertStore(window.localStorage);
    window.localStorage.clear();
    expect(store.refresh()).toEqual([]);
  });

  it("个别条目读不懂时只丢那一条，并记日志；超过上限的截掉", () => {
    put([alertAt(1), { ...alertAt(2), side: "sideways" }, "x", alertAt(3)]);
    expect(createPriceAlertStore(window.localStorage).getState().alerts).toEqual([alertAt(1), alertAt(3)]);
    expect(events).toEqual(["price_alerts.dropped"]);
    put(Array.from({ length: APP_CONFIG.priceAlerts.max + 5 }, (_, n) => alertAt(n + 1)));
    expect(createPriceAlertStore(window.localStorage).getState().alerts).toHaveLength(APP_CONFIG.priceAlerts.max);
  });

  it.each(["{not json", "null", '{"alerts":[]}'])("整份读不懂：刚打开时当作没有，运行中保留手上的：%s", (raw) => {
    put(raw);
    const store = createPriceAlertStore(window.localStorage);
    expect(store.getState().alerts).toEqual([]);
    expect(events).toEqual(["price_alerts.invalid"]);
    store.save([alertAt(1)]);
    put(raw);
    expect(store.refresh()).toEqual([alertAt(1)]);
  });

  it("存不进去：本页照常用，并标明没存住", () => {
    const broken = {
      getItem: vi.fn(() => {
        throw new Error("denied");
      }),
      setItem: vi.fn(() => {
        throw new Error("quota");
      }),
    };
    const store = createPriceAlertStore(broken);
    store.save([alertAt(1)]);
    expect(store.getState()).toEqual({ alerts: [alertAt(1)], saved: false });
    expect(store.refresh()).toEqual([alertAt(1)]);
    expect(events).toContain("price_alerts.save_failed");
  });

  it("上次没存进去：不拿存储里的旧内容盖掉手上的", () => {
    put([alertAt(1)]);
    let full = true;
    const store = createPriceAlertStore({
      getItem: (key) => window.localStorage.getItem(key),
      setItem: (key, value) => {
        if (full) throw new Error("quota");
        window.localStorage.setItem(key, value);
      },
    });
    store.save([alertAt(2), alertAt(1)]);
    expect(store.refresh()).toEqual([alertAt(2), alertAt(1)]);
    full = false;
    store.save(store.refresh());
    expect(store.getState().saved).toBe(true);
    expect(stored()).toEqual([alertAt(2), alertAt(1)]);
  });
});
