import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { PrefsProvider } from "../../app/PrefsProvider.tsx";
import { PrefsContext, usePrefs } from "../../app/prefsContext.ts";
import { ServicesContext } from "../../app/servicesContext.ts";
import { APP_CONFIG } from "../../config.ts";
import { stubAudioContext, stubNotification } from "../../test/browserAlerts.ts";
import { flushLocks, stubLocks } from "../../test/fakeLocks.ts";
import { storePrefs } from "../../test/liveSync.ts";
import { FIXTURE_NOW_MS, fakeServices } from "../../test/render.tsx";
import type { FakeServices } from "../../test/render.tsx";
import { AlertOutputProvider } from "../alerts/AlertOutputProvider.tsx";
import { PRICE_ALERTS_KEY, createPriceAlertStore } from "./priceAlertStore.ts";
import { usePriceAlerts } from "./priceAlertsContext.ts";
import type { PriceAlertsApi } from "./priceAlertsContext.ts";
import { PriceAlertsProvider } from "./PriceAlertsProvider.tsx";

const LOCKED = "回放时不提醒";

function Grab({ onApi }: { readonly onApi: (api: PriceAlertsApi) => void }) {
  onApi(usePriceAlerts());
  return null;
}

/** 只改「提醒锁住了没有」，模拟进出历史回放。 */
function Lock({ locked, children }: { readonly locked: boolean; readonly children: React.ReactNode }) {
  const base = usePrefs();
  return <PrefsContext value={locked ? { ...base, alertsLocked: LOCKED } : base}>{children}</PrefsContext>;
}

function setup(services: FakeServices = fakeServices()) {
  const holder: { api: PriceAlertsApi | null } = { api: null };
  const ui = (locked: boolean) => (
    <ServicesContext value={services}>
      <PrefsProvider>
        <Lock locked={locked}>
          <AlertOutputProvider>
            <PriceAlertsProvider>
              <Grab
                onApi={(api) => {
                  holder.api = api;
                }}
              />
            </PriceAlertsProvider>
          </AlertOutputProvider>
        </Lock>
      </PrefsProvider>
    </ServicesContext>
  );
  const view = render(ui(false));
  const api = (): PriceAlertsApi => holder.api!;
  const tick = (price: number, atS: number) => {
    services.clock.nowMs = FIXTURE_NOW_MS + atS * 1000;
    act(() => {
      services.priceStore.apply({ symbol: "BTC", price, ts_ms: FIXTURE_NOW_MS + atS * 1000 });
    });
  };
  const add = (target: number, note?: string) => {
    let outcome: ReturnType<PriceAlertsApi["add"]> = null;
    act(() => {
      outcome = api().add(target, note);
    });
    return outcome;
  };
  const setLocked = (locked: boolean) => {
    view.rerender(ui(locked));
  };
  return { ...view, services, api, tick, add, setLocked };
}

/** 别的标签页刚发现全部到价。 */
const fireAll =
  (foundMs: number, ms = foundMs) =>
  (store: ReturnType<typeof createPriceAlertStore>): void => {
    const fired = { ms, foundMs, price: 97_510, found: { kind: "live" as const }, seen: false };
    store.save(store.getState().alerts.map((alert) => ({ ...alert, fired })));
  };

const notice = () => screen.queryByRole("alert", { name: "到价" });
/** 别的标签页改了存储：写进去并派发浏览器给其它标签页的事件。 */
function otherTab(change: (store: ReturnType<typeof createPriceAlertStore>) => void): void {
  change(createPriceAlertStore(window.localStorage));
  act(() => {
    window.dispatchEvent(new StorageEvent("storage", { key: PRICE_ALERTS_KEY }));
  });
}

describe("到价提醒", () => {
  it("到价：响一声、弹通知、页面上列出什么时候什么价；只提醒一次", () => {
    storePrefs({ sentinelSound: true, sentinelNotify: true });
    const audio = stubAudioContext();
    const api = stubNotification({ permission: "granted" });
    const page = setup();
    page.tick(97_400, 0);
    expect(page.add(97_500, "裸 POC（月）")).toBeNull();
    expect(notice()).toBeNull();
    page.tick(97_512.3, 1);
    expect(audio.oscillators).toHaveLength(2);
    expect(api.shown.map((note) => note.title)).toEqual(["到价提醒 · BTC 涨到 97,500"]);
    expect(notice()).toHaveTextContent(/BTC 涨到 97,500.*裸 POC（月）.*\d\d-\d\d \d\d:\d\d 触发，当时 97,512\.30/);
    page.tick(97_400, 2);
    page.tick(97_600, 3);
    expect(api.shown).toHaveLength(1);
    expect(page.api().alerts).toHaveLength(1);
  });

  it("点「知道了」收起页面上的提示，记录还在", async () => {
    const page = setup();
    page.tick(97_400, 0);
    page.add(97_500);
    page.tick(97_510, 1);
    await userEvent.click(within(notice()!).getByRole("button", { name: "知道了" }));
    expect(notice()).toBeNull();
    expect(page.api().alerts[0]?.fired).toMatchObject({ price: 97_510, seen: true });
  });

  it("没设提醒、或都触发过时不登记价格轮询；有等着的才登记", () => {
    const release = vi.fn();
    const services = { ...fakeServices(), priceFeed: { retain: vi.fn(() => release) } };
    const page = setup(services);
    expect(services.priceFeed.retain).not.toHaveBeenCalled();
    page.tick(97_400, 0);
    page.add(97_500);
    expect(services.priceFeed.retain).toHaveBeenCalledTimes(1);
    page.tick(97_510, 1);
    expect(release).toHaveBeenCalledTimes(1);
  });

  it("回放期间不判断、不显示、也设不了；回来后第一个价格已越过就触发", () => {
    const page = setup();
    page.tick(97_400, 0);
    page.add(97_500);
    page.setLocked(true);
    expect(page.api().locked).toBe(LOCKED);
    expect(page.add(98_000)).toBe("locked");
    page.tick(97_600, 1);
    expect(page.api().alerts[0]?.fired).toBeNull();
    page.setLocked(false);
    page.tick(97_700, 120);
    expect(page.api().alerts[0]?.fired).toMatchObject({ price: 97_600 });
    expect(notice()).toHaveTextContent("BTC 涨到 97,500");
  });

  it("条数上限与重复价位给出原因", () => {
    const page = setup();
    expect(page.add(97_500)).toBe("no_price");
    page.tick(97_400, 0);
    for (let n = 0; n < APP_CONFIG.priceAlerts.max; n += 1) expect(page.add(98_000 + n)).toBeNull();
    expect(page.add(98_000)).toBe("duplicate");
    expect(page.add(99_000)).toBe("full");
  });
});

describe("到价提醒 · 几个标签页", () => {
  it("别的标签页增删，这里跟着变；这里删的也存回去", () => {
    const page = setup();
    page.tick(97_400, 0);
    page.add(97_500);
    page.add(98_000);
    otherTab((store) => {
      store.save(store.getState().alerts.filter((alert) => alert.target !== 98_000));
    });
    expect(page.api().alerts.map((alert) => alert.target)).toEqual([97_500]);
    act(() => {
      page.api().remove(page.api().alerts[0]!.id);
    });
    expect(createPriceAlertStore(window.localStorage).getState().alerts).toEqual([]);
  });

  it("别的标签页先发现到价：通知由它弹，声音由拿着锁的本页响一声；自己的价格随后到也不重复", async () => {
    storePrefs({ sentinelSound: true, sentinelNotify: true });
    stubLocks();
    const audio = stubAudioContext();
    const api = stubNotification({ permission: "granted" });
    const page = setup();
    await userEvent.click(document.body); // 解锁声音，随后拿到锁
    await act(flushLocks);
    page.tick(97_400, 0);
    page.add(97_500);
    otherTab(fireAll(FIXTURE_NOW_MS + 1000));
    expect(audio.oscillators).toHaveLength(2);
    expect(api.shown).toHaveLength(0);
    expect(notice()).toHaveTextContent("BTC 涨到 97,500");
    page.tick(97_510, 1);
    expect(audio.oscillators).toHaveLength(2);
    expect(api.shown).toHaveLength(0);
  });

  it("行情本身晚到（推送积压、服务器的钟偏了）：别的标签页刚发现的，本页照样响", async () => {
    storePrefs({ sentinelSound: true });
    stubLocks();
    const audio = stubAudioContext();
    const page = setup();
    await userEvent.click(document.body);
    await act(flushLocks);
    page.tick(97_400, 0);
    page.add(97_500);
    page.services.clock.nowMs = FIXTURE_NOW_MS + 61_000;
    otherTab(fireAll(FIXTURE_NOW_MS + 61_000, FIXTURE_NOW_MS + 1000));
    expect(audio.oscillators).toHaveLength(2);
  });

  it("过了一阵才得知的到价（本页刚从休眠里醒来）不补响", async () => {
    storePrefs({ sentinelSound: true });
    stubLocks();
    const audio = stubAudioContext();
    const page = setup();
    await userEvent.click(document.body);
    await act(flushLocks);
    page.tick(97_400, 0);
    page.add(97_500);
    page.services.clock.nowMs = FIXTURE_NOW_MS + 600_000;
    otherTab(fireAll(FIXTURE_NOW_MS + 1000));
    expect(audio.oscillators).toHaveLength(0);
    expect(notice()).toHaveTextContent("BTC 涨到 97,500");
  });
});
