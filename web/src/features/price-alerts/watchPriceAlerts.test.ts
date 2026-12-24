import { beforeEach, describe, expect, it, vi } from "vitest";

import { createPriceStore } from "../../data/price.ts";
import { addAlert } from "./priceAlertModel.ts";
import type { FiredAlert } from "./priceAlertModel.ts";
import { createPriceAlertStore } from "./priceAlertStore.ts";
import { watchPriceAlerts } from "./watchPriceAlerts.ts";

const T0 = 1_797_674_400_000;
const LIMITS = { max: 20, maxRatio: 10 };

/** 一个标签页：自己的价格、自己的提醒列表（存储与别的标签页共用）。 */
function openTab() {
  const prices = createPriceStore({ symbol: "BTC", nowMs: () => T0 });
  const alerts = createPriceAlertStore(window.localStorage);
  const calls: { readonly targets: readonly number[]; readonly mine: boolean }[] = [];
  const onFired = vi.fn((fired: readonly FiredAlert[], mine: boolean) => {
    calls.push({ targets: fired.map((alert) => alert.target), mine });
  });
  const last = { current: null };
  const start = () => watchPriceAlerts({ alerts, prices, last, maxGapMs: 10_000, nowMs: () => T0, onFired });
  const tick = (price: number, atS: number) => {
    prices.apply({ symbol: "BTC", price, ts_ms: T0 + atS * 1000 });
  };
  const add = (target: number) => {
    const result = addAlert(alerts.refresh(), { target, note: null }, prices.getState().tick, LIMITS);
    if (!result.ok) throw new Error(result.reason);
    alerts.save(result.alerts);
  };
  const fired = () => alerts.getState().alerts.map((alert) => alert.fired);
  return { prices, alerts, calls, start, tick, add, fired };
}

describe("盯价格", () => {
  let tab: ReturnType<typeof openTab>;
  beforeEach(() => {
    window.localStorage.clear();
    tab = openTab();
  });

  it("到价时回调一次并存下来；停止后不再判断", () => {
    const stop = tab.start();
    tab.tick(97_400, 0);
    tab.add(97_500);
    tab.add(98_000);
    tab.tick(97_510, 1);
    tab.tick(97_600, 2);
    expect(tab.calls).toEqual([{ targets: [97_500], mine: true }]);
    expect(createPriceAlertStore(window.localStorage).getState().alerts.map((alert) => alert.fired?.price ?? null)).toEqual([
      null,
      97_510,
    ]);
    stop();
    tab.tick(98_500, 3);
    expect(tab.calls).toHaveLength(1);
  });

  it("停下来（断线、回放）又恢复：第一个新价格越过就触发，并注明中断多久", () => {
    const stop = tab.start();
    tab.tick(97_400, 0);
    tab.add(97_500);
    stop();
    tab.start();
    expect(tab.calls).toEqual([]);
    tab.tick(98_000, 600);
    expect(tab.calls).toEqual([{ targets: [97_500], mine: true }]);
    expect(tab.fired()).toMatchObject([{ found: { kind: "gap", gapMs: 600_000 } }]);
  });

  it("重新打开页面：第一个价格已经越过也触发，注明是打开时发现的", () => {
    tab.tick(97_400, 0);
    tab.add(97_500);
    const reopened = openTab();
    reopened.start();
    reopened.tick(97_800, 3600);
    expect(reopened.fired()).toMatchObject([{ price: 97_800, found: { kind: "opened" } }]);
  });

  it("另一个标签页先发现：本页不再判一次，只报「不是我发现的」", () => {
    tab.start();
    tab.tick(97_400, 0);
    tab.add(97_500);
    const other = openTab();
    other.start();
    other.tick(97_400, 0);
    tab.tick(97_510, 1);
    // storage 事件还没到，自己的价格先到：保存前重读一遍就知道了。
    other.tick(97_510, 1);
    expect(tab.calls).toEqual([{ targets: [97_500], mine: true }]);
    expect(other.calls).toEqual([{ targets: [97_500], mine: false }]);
    other.alerts.refresh();
    expect(other.calls).toHaveLength(1);
  });

  it("另一个标签页删掉的提醒不会再触发，也不会被存回来", () => {
    tab.start();
    tab.tick(97_400, 0);
    tab.add(97_500);
    const other = openTab();
    other.alerts.save([]);
    tab.tick(97_510, 1);
    expect(tab.calls).toEqual([]);
    expect(createPriceAlertStore(window.localStorage).getState().alerts).toEqual([]);
  });
});
