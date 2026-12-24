import { act, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { APP_CONFIG } from "../config.ts";
import { TERMINAL_BLOCK_NAMES } from "../contract/index.ts";
import { stubNotification } from "../test/browserAlerts.ts";
import { freshEvent, liveServices, pull, serverAdds, storePrefs } from "../test/liveSync.ts";
import { FIXTURE_NOW_MS, renderWithApp } from "../test/render.tsx";
import { AT, renderReplay } from "../test/replay.tsx";
import { AppRoutes } from "./AppRoutes.tsx";
import { PAGES, scopeBlocks } from "./pageScope.ts";

const ALERT_BLOCKS = ["sentinels", "chain_sentinels"];

describe("scopeBlocks · 这会儿要同步哪些块", () => {
  const quiet = { alerting: false, background: false };

  it("平时就是当前页面的块；开着提醒时加上两个哨兵块，不重复", () => {
    expect(scopeBlocks(PAGES.squeeze, quiet)).toBe(PAGES.squeeze.blocks);
    expect(scopeBlocks(PAGES.squeeze, { ...quiet, alerting: true })).toEqual(["squeeze", "core", ...ALERT_BLOCKS]);
    expect([...scopeBlocks(PAGES.terminal, { ...quiet, alerting: true })].sort()).toEqual([...TERMINAL_BLOCK_NAMES].sort());
  });

  it("在后台：只留提醒要用的；没开提醒就什么都不同步", () => {
    expect(scopeBlocks(PAGES.terminal, { alerting: true, background: true })).toEqual(ALERT_BLOCKS);
    expect(scopeBlocks(PAGES.terminal, { alerting: false, background: true })).toEqual([]);
  });

  it("不在数据页面上（登录页）：开着提醒也不同步", () => {
    expect(scopeBlocks(null, { alerting: true, background: false })).toEqual([]);
  });
});

// 整页渲染：机器忙的时候默认的 5 秒不够。
describe("页面在后台时缩小同步范围", { timeout: 20_000 }, () => {
  let visibility: DocumentVisibilityState = "visible";
  let notified: () => readonly string[] = () => [];
  const show = (next: DocumentVisibilityState): void => {
    visibility = next;
    act(() => {
      document.dispatchEvent(new Event("visibilitychange"));
    });
  };
  const wait = async (ms: number): Promise<void> => {
    await act(async () => {
      await vi.advanceTimersByTimeAsync(ms);
    });
  };

  beforeEach(() => {
    visibility = "visible";
    vi.useFakeTimers();
    vi.spyOn(document, "visibilityState", "get").mockImplementation(() => visibility);
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  async function openTerminal(prefs: Record<string, unknown>) {
    storePrefs(prefs);
    const { shown } = stubNotification({ permission: "granted" });
    notified = () => shown.map((note) => note.title);
    const services = liveServices();
    renderWithApp(<AppRoutes />, { route: "/terminal", services });
    await wait(0);
    expect(services.blockStore.getState().market.status).toBe("ready");
    return services;
  }

  it("隐藏满 60 秒才缩小；回来立刻恢复并对账", async () => {
    const services = await openTerminal({ sentinelNotify: true });
    show("hidden");
    await wait(APP_CONFIG.sync.backgroundAfterMs - 1);
    expect(services.syncScope.getState()).toContain("market");
    await wait(1);
    expect(services.syncScope.getState()).toEqual(ALERT_BLOCKS);

    show("visible");
    expect(services.syncScope.getState()).toContain("market");
    expect(services.blockStore.getState().market.status).toBe("loading");
    await wait(0);
    expect(services.blockStore.getState().market.status).toBe("ready");
  });

  it("切走不到 60 秒就回来：什么都不变", async () => {
    const services = await openTerminal({});
    const before = services.syncScope.getState();
    show("hidden");
    await wait(30_000);
    show("visible");
    await wait(APP_CONFIG.sync.backgroundAfterMs);
    expect(services.syncScope.getState()).toBe(before);
  });

  it("没开提醒：后台一个块都不同步，回来恢复", async () => {
    const services = await openTerminal({});
    show("hidden");
    await wait(APP_CONFIG.sync.backgroundAfterMs);
    expect(services.syncScope.getState()).toEqual([]);
    // 离开了六小时：手上的数据早就旧了，但那是页面没在取，回来的一刻不能说成「数据过期」。
    services.clock.nowMs = FIXTURE_NOW_MS + 6 * 3_600_000;
    await wait(APP_CONFIG.health.tickMs);
    expect(screen.queryAllByText(/数据过期/).length).toBeGreaterThan(0);
    show("visible");
    expect(services.syncScope.getState()).toEqual(TERMINAL_BLOCK_NAMES);
    expect(screen.queryAllByText(/数据过期|数据延迟/)).toEqual([]);
  });

  /** 电脑合盖休眠：墙上的钟走了 ms，定时器却没有跑。 */
  const sleep = (services: { readonly clock: { nowMs: number } }, ms: number): void => {
    vi.setSystemTime(Date.now() + ms);
    services.clock.nowMs += ms;
  };

  it("合盖休眠时 60 秒的定时器没走完：醒来照样先对账，不说成「数据过期」", async () => {
    const services = await openTerminal({});
    show("hidden");
    await wait(5_000);
    sleep(services, 6 * 3_600_000);
    show("visible");
    expect(services.syncScope.getState()).toEqual(TERMINAL_BLOCK_NAMES);
    expect(services.blockStore.getState().market.status).toBe("loading");
    expect(screen.queryAllByText(/数据过期|数据延迟/)).toEqual([]);
  });

  it("开着提醒在后台休眠：醒来时哨兵块也重新对账，休眠期间的事件不补响", async () => {
    const services = await openTerminal({ sentinelNotify: true });
    show("hidden");
    await wait(APP_CONFIG.sync.backgroundAfterMs * 3);
    expect(services.blockStore.getState().sentinels.status).toBe("ready");
    sleep(services, 5 * 60_000);
    serverAdds(services, "sentinels", [freshEvent(1, { ts_ms: services.clock.nowMs - 2 * 60_000 })]);
    show("visible");
    expect(services.blockStore.getState().sentinels.status).toBe("loading");
    await wait(0);
    expect(notified()).toEqual([]);
    serverAdds(services, "sentinels", [freshEvent(2, { ts_ms: services.clock.nowMs })]);
    await pull(services, "sentinels");
    expect(notified()).toHaveLength(1);
  });

  it("在后台一直没停过：回来时哨兵块不重来，刚响过的那条还高亮着", async () => {
    const services = await openTerminal({ sentinelNotify: true });
    show("hidden");
    await wait(APP_CONFIG.sync.backgroundAfterMs * 5);
    show("visible");
    expect(services.blockStore.getState().market.status).toBe("loading");
    expect(services.blockStore.getState().sentinels.status).toBe("ready");
  });

  it("历史回放里休眠再醒来：不动它", async () => {
    const { services } = renderReplay({ route: `/terminal?at=${AT}` });
    await wait(0);
    const before = services.syncScope.getState();
    const seen = vi.fn();
    services.syncScope.subscribe(seen);
    show("hidden");
    sleep(services, 6 * 3_600_000);
    show("visible");
    expect(services.syncScope.getState()).toBe(before);
    expect(seen).not.toHaveBeenCalled();
  });

  it("历史回放没有轮询，在后台也不动它", async () => {
    const { services } = renderReplay({ route: `/terminal?at=${AT}` });
    await wait(0);
    show("hidden");
    await wait(APP_CONFIG.sync.backgroundAfterMs);
    expect(services.syncScope.getState()).toEqual(TERMINAL_BLOCK_NAMES);
  });
});
