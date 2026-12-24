import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { AlertSwitches } from "../features/alerts/AlertSwitches.tsx";
import type { PriceAlert } from "../features/price-alerts/priceAlertModel.ts";
import { PRICE_ALERTS_KEY } from "../features/price-alerts/priceAlertStore.ts";
import type { PrefsStorage } from "../lib/prefs.ts";
import { stubNotification } from "../test/browserAlerts.ts";
import { storePrefs } from "../test/liveSync.ts";
import { FIXTURE_NOW_MS, fakeServices, renderWithApp } from "../test/render.tsx";
import type { FakeServices } from "../test/render.tsx";

/**
 * 两套应用共用一份存储，当成同一个浏览器里的两个标签页。
 * 与浏览器一致：值真的变了才派发 storage 事件。（写的那一方也会收到，它读到的就是自己刚写的，不影响结果。）
 */
const shared: PrefsStorage = {
  getItem: (key) => window.localStorage.getItem(key),
  setItem: (key, value) => {
    if (window.localStorage.getItem(key) === value) return;
    window.localStorage.setItem(key, value);
    window.dispatchEvent(new StorageEvent("storage", { key }));
  },
};

function openTab() {
  const services: FakeServices = { ...fakeServices(), storage: shared };
  const view = renderWithApp(<AlertSwitches label="提醒" soundTitle="" notifyTitle="" />, { services, route: "/squeeze" });
  return { services, notify: within(view.container).getByRole("switch", { name: "浏览器通知" }) };
}

const WAITING: PriceAlert = {
  id: "a97500",
  target: 97_500,
  side: "up",
  note: null,
  setMs: FIXTURE_NOW_MS - 60_000,
  fired: null,
};

const tick = (services: FakeServices, price: number, atS: number): void => {
  act(() => {
    services.priceStore.apply({ symbol: "BTC", price, ts_ms: FIXTURE_NOW_MS + atS * 1000 });
  });
};

describe("两个标签页 · 在其中一个重新授权通知", () => {
  it("没点开关的那个跟着打开；由它先发现到价时，通知弹出一次", async () => {
    // 与应用自己存下的一字不差：重新授权时写回同样的内容，浏览器不会派发事件。
    storePrefs({ sentinelSound: false, sentinelNotify: true });
    window.localStorage.setItem(PRICE_ALERTS_KEY, JSON.stringify([WAITING]));
    const api = stubNotification({ permission: "default", answer: "granted" });
    const clicked = openTab();
    const other = openTab();
    expect(other.notify).toHaveAttribute("aria-checked", "false");

    await userEvent.click(clicked.notify);
    expect(clicked.notify).toHaveAttribute("aria-checked", "true");
    // 另一个标签页的重新渲染不在点击的等待范围里，机器忙时会晚一拍。
    await waitFor(() => {
      expect(other.notify).toHaveAttribute("aria-checked", "true");
    });
    expect(other.services.syncScope.getState()).toContain("sentinels");

    tick(other.services, 97_510, 1);
    tick(clicked.services, 97_510, 1);
    expect(api.shown.map((note) => note.title)).toEqual(["通知已开启", "到价提醒 · BTC 涨到 97,500"]);
    expect(screen.getAllByRole("alert", { name: "到价" })).toHaveLength(2);
  });
});
