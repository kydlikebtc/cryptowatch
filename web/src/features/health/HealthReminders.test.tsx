import { act, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AppRoutes } from "../../app/AppRoutes.tsx";
import { APP_CONFIG } from "../../config.ts";
import { SchemaVersionError } from "../../contract/index.ts";
import { stubAudioContext, stubNotification } from "../../test/browserAlerts.ts";
import { blockFixture } from "../../test/fixtures.ts";
import { liveServices, storePrefs } from "../../test/liveSync.ts";
import { FIXTURE_NOW_MS, fakeServices, renderWithApp } from "../../test/render.tsx";
import type { FakeOptions, FakeServices } from "../../test/render.tsx";
import { renderReplay } from "../../test/replay.tsx";
import type { PriceAlert } from "../price-alerts/priceAlertModel.ts";
import { PRICE_ALERTS_KEY } from "../price-alerts/priceAlertStore.ts";
import { SQUEEZE_ALERTS_KEY } from "../squeeze-alerts/squeezeAlertSettings.ts";
import { HealthBanner } from "./HealthBanner.tsx";

/** 「提醒开」而提醒其实到不了：告警条要说出来。 */
const T0 = 1_797_674_400_000;
/** 60 秒一轮的哨兵块已经过期，10 分钟一轮的妖币页两个块还新鲜。 */
const SENTINELS_STALE = T0 + 200_000;
const SENTINEL = "哨兵提醒可能收不到";
const PRICE = "到价提醒可能收不到";
const { sourceDownMs, tickMs } = APP_CONFIG.health;

const banner = () => screen.getByTestId("health-banner");

async function settled(services: FakeServices): Promise<void> {
  await waitFor(() => {
    const scope = services.syncScope.getState();
    expect(scope.length).toBeGreaterThan(0);
    for (const name of scope) expect(services.blockStore.getState()[name].refreshing).toBe(false);
    for (const name of scope) expect(services.blockStore.getState()[name].status).not.toMatch(/idle|loading/);
  });
}

async function wait(ms: number): Promise<void> {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}

/** 服务端时钟走了 ms，页面到下一拍才重新判断。需要假定时器。 */
async function pass(services: FakeServices, ms: number): Promise<void> {
  services.clock.nowMs += ms;
  await wait(tickMs);
}

async function openBanner(options: FakeOptions, route = "/squeeze"): Promise<FakeServices> {
  const services = fakeServices(options);
  renderWithApp(<HealthBanner />, { services, route });
  await settled(services);
  return services;
}

describe("告警条 · 哨兵数据断了", () => {
  it("开着提醒、哨兵过期：妖币页有说明", async () => {
    storePrefs({ sentinelSound: true });
    stubAudioContext();
    await openBanner({ nowMs: SENTINELS_STALE });
    expect(banner()).toHaveTextContent(`${SENTINEL}很久没有更新：哨兵（3 分钟前）、链上哨兵（3 分钟前）`);
  });

  it("开着提醒、数据版本不兼容：妖币页写明原因", async () => {
    storePrefs({ sentinelNotify: true });
    stubNotification({ permission: "granted" });
    await openBanner({ sentinels: new SchemaVersionError("sentinels", "sentinels-9.0", [1]) });
    expect(banner()).toHaveTextContent(`${SENTINEL}哨兵：数据版本不兼容（服务端 sentinels-9.0`);
  });

  it("提醒关着：不说，哪怕手上有在终端页取过、早就旧了的哨兵数据", async () => {
    const services = fakeServices({ nowMs: SENTINELS_STALE });
    await services.blockStore.refresh("sentinels");
    renderWithApp(<HealthBanner />, { services, route: "/squeeze" });
    await settled(services);
    expect(banner()).not.toHaveTextContent(SENTINEL);
  });

  it("只有一侧还没有数据：不说", async () => {
    storePrefs({ sentinelSound: true });
    stubAudioContext();
    const services = await openBanner({ chain_sentinels: null });
    expect(services.blockStore.getState().chain_sentinels.status).toBe("no_data");
    expect(banner()).not.toHaveTextContent(SENTINEL);
  });

  it("终端页已经在「数据过期」里点了哨兵的名，不重复", async () => {
    storePrefs({ sentinelSound: true });
    stubAudioContext();
    await openBanner({ nowMs: SENTINELS_STALE }, "/terminal");
    expect(banner()).toHaveTextContent(/数据过期.*哨兵（3 分钟前）/);
    expect(banner()).not.toHaveTextContent(SENTINEL);
  });
});

describe("告警条 · 刚恢复哨兵提醒", () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  /** 期间插进告警条的文字，哪怕同一拍里又撤掉了：读屏会念出来。 */
  function recordAdded(): () => string {
    const added: string[] = [];
    const take = (records: readonly MutationRecord[]): void => {
      for (const record of records) for (const node of record.addedNodes) added.push(node.textContent ?? "");
    };
    const observer = new MutationObserver(take);
    observer.observe(banner(), { childList: true, subtree: true });
    return () => {
      take(observer.takeRecords());
      observer.disconnect();
      return added.join();
    };
  }

  it("静音了很久再打开：先对账，不拿停取之前的旧数据说断了，一闪也不行", async () => {
    storePrefs({ sentinelSound: true });
    stubAudioContext();
    const services = liveServices();
    renderWithApp(<AppRoutes />, { route: "/squeeze", services });
    await wait(0);
    fireEvent.click(screen.getByRole("button", { name: "提醒开" }));
    await pass(services, 200_000);
    const added = recordAdded();
    for (const name of ["sentinels", "chain_sentinels"] as const) {
      const envelope = { ...blockFixture(name), generated_ms: services.clock.nowMs };
      services.replies[name] = { status: "ok", envelope, etag: '"fresh"' };
    }
    fireEvent.click(screen.getByRole("button", { name: "提醒已关" }));
    await wait(0);
    expect(services.blockStore.getState().sentinels.envelope?.generated_ms).toBe(services.clock.nowMs);
    expect(added()).not.toContain(SENTINEL);
    expect(banner()).not.toHaveTextContent(SENTINEL);
  });
});

const waitingAt = (target: number): PriceAlert => ({
  id: `a${target}`,
  target,
  side: "up",
  note: null,
  setMs: T0,
  fired: null,
});
const put = (...alerts: readonly PriceAlert[]): void => {
  window.localStorage.setItem(PRICE_ALERTS_KEY, JSON.stringify(alerts));
};
const PRICE_AT_OPEN = { symbol: "BTC", price: 97_400, ts_ms: FIXTURE_NOW_MS };

describe("告警条 · 实时价断了", () => {
  let visibility: DocumentVisibilityState = "visible";
  beforeEach(() => {
    visibility = "visible";
    vi.useFakeTimers();
    vi.spyOn(document, "visibilityState", "get").mockImplementation(() => visibility);
  });
  afterEach(() => {
    vi.useRealTimers();
  });
  const show = (next: DocumentVisibilityState): void => {
    visibility = next;
    act(() => {
      document.dispatchEvent(new Event("visibilitychange"));
    });
  };
  const tick = (services: FakeServices, price: number): void => {
    act(() => {
      services.priceStore.apply({ symbol: "BTC", price, ts_ms: services.clock.nowMs });
    });
  };
  async function open(route: string, options: FakeOptions = { price: PRICE_AT_OPEN }): Promise<FakeServices> {
    const services = fakeServices(options);
    renderWithApp(<HealthBanner />, { services, route });
    await wait(0);
    return services;
  }

  it.each(["/squeeze", "/terminal"])("%s：有等着的到价提醒，停价超过时限才说；新价一到就撤掉", async (route) => {
    put(waitingAt(99_000));
    const services = await open(route);
    await pass(services, sourceDownMs);
    expect(banner()).not.toHaveTextContent(PRICE);
    await pass(services, 60_000);
    expect(banner()).toHaveTextContent(`${PRICE}实时价已经 6 分钟没有更新，恢复之前到价不会提醒。`);
    tick(services, 97_500);
    expect(banner()).not.toHaveTextContent(PRICE);
  });

  it("没设提醒、或都触发过了：停价也不说", async () => {
    const fired = { ms: T0, foundMs: T0, price: 97_300, found: { kind: "live" as const }, seen: true };
    put({ ...waitingAt(97_200), fired });
    const services = await open("/squeeze");
    await pass(services, sourceDownMs * 2);
    expect(banner()).not.toHaveTextContent(PRICE);
  });

  it("打开页面后一直没收到价：从打开时算起", async () => {
    put(waitingAt(99_000));
    const services = await open("/squeeze", {});
    await pass(services, sourceDownMs);
    expect(banner()).not.toHaveTextContent(PRICE);
    await pass(services, 60_000);
    expect(banner()).toHaveTextContent(PRICE);
  });

  it("本页一直没在取价，别的标签页刚设了一条：先取一轮，不拿旧价闪一下；取不到再说", async () => {
    const services = await open("/squeeze");
    await pass(services, sourceDownMs * 2);
    put(waitingAt(99_000));
    act(() => {
      window.dispatchEvent(new StorageEvent("storage", { key: PRICE_ALERTS_KEY }));
    });
    expect(services.priceFeed.retain).toHaveBeenCalled();
    expect(banner()).not.toHaveTextContent(PRICE);
    await pass(services, tickMs);
    expect(banner()).toHaveTextContent(PRICE);
  });

  it("合盖休眠醒来：先等新价，不把休眠说成停价；还是等不到再说", async () => {
    put(waitingAt(99_000));
    const services = await open("/squeeze");
    show("hidden");
    await wait(5_000);
    vi.setSystemTime(Date.now() + 6 * 3_600_000);
    services.clock.nowMs += 6 * 3_600_000;
    show("visible");
    await wait(tickMs);
    expect(banner()).not.toHaveTextContent(PRICE);
    await pass(services, sourceDownMs + 60_000);
    expect(banner()).toHaveTextContent(PRICE);
  });
});

describe("告警条 · 历史回放", () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  it("回放中不说；回到实时先等新价，不把回放的这段时间说成停价；还是等不到再说", async () => {
    put(waitingAt(99_000));
    storePrefs({ sentinelSound: true });
    stubAudioContext();
    const { services } = renderReplay({ route: "/squeeze", services: fakeServices({ price: PRICE_AT_OPEN }) });
    await wait(0);
    fireEvent.click(screen.getByRole("button", { name: "回放" }));
    await pass(services, sourceDownMs * 2);
    expect(screen.getByRole("region", { name: "历史回放" })).toBeInTheDocument();
    expect(banner()).not.toHaveTextContent(/提醒可能收不到/);
    fireEvent.click(screen.getByRole("button", { name: "回到实时" }));
    expect(banner()).not.toHaveTextContent(PRICE);
    await pass(services, tickMs);
    expect(banner()).not.toHaveTextContent(PRICE);
    await pass(services, sourceDownMs);
    expect(banner()).toHaveTextContent(PRICE);
  });
});

describe("告警条 · 妖币数据断了", () => {
  const squeeze = blockFixture("squeeze");
  const nowMs = squeeze.generated_ms + 3 * squeeze.cadence_s * 1000 + 60_000;
  const SQUEEZE = "妖币提醒可能收不到";

  it("妖币提醒开着、人在终端页：说明；提醒关着就不说（那一页本来就不用妖币数据）", async () => {
    storePrefs({ sentinelNotify: true });
    stubNotification({ permission: "granted" });
    window.localStorage.setItem(SQUEEZE_ALERTS_KEY, JSON.stringify({ on: true, stages: ["IGNITE"], watch: [] }));
    await openBanner({ nowMs }, "/terminal");
    expect(banner()).toHaveTextContent(`${SQUEEZE}很久没有更新：妖币雷达（31 分钟前）`);
  });

  it("提醒关着：终端页不提妖币", async () => {
    storePrefs({ sentinelNotify: true });
    stubNotification({ permission: "granted" });
    await openBanner({ nowMs }, "/terminal");
    expect(banner()).not.toHaveTextContent(SQUEEZE);
  });
});
