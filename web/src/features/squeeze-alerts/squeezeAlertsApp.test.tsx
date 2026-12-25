import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AppRoutes } from "../../app/AppRoutes.tsx";
import { APP_CONFIG } from "../../config.ts";
import { ApiError } from "../../data/http.ts";
import { PREFS_KEY } from "../../lib/prefs.ts";
import type { PrefsStorage } from "../../lib/prefs.ts";
import { stubAudioContext, stubNotification } from "../../test/browserAlerts.ts";
import { stubLocks } from "../../test/fakeLocks.ts";
import type { FakeLocks } from "../../test/fakeLocks.ts";
import { liveServices, pull, storePrefs } from "../../test/liveSync.ts";
import { fakeServices, renderWithApp } from "../../test/render.tsx";
import type { FakeServices } from "../../test/render.tsx";
import { AT, renderReplay } from "../../test/replay.tsx";
import { ROUND_MS, candidateAt, roundMs, serverRound, signalAt, stageName } from "../../test/squeezeRounds.ts";
import type { RoundRows } from "../../test/squeezeRounds.ts";
import { LEDGER_KEY } from "./alertLedger.ts";
import { SQUEEZE_ALERTS_CONFIG } from "./config.ts";
import { DEFAULT_SETTINGS, SQUEEZE_ALERTS_KEY } from "./squeezeAlertSettings.ts";
import type { SqueezeAlertSettings } from "./squeezeAlertSettings.ts";

/** 妖币提醒接进整套应用：什么时候响、什么时候不响、什么时候重新建基线。 */

const storeSettings = (patch: Partial<SqueezeAlertSettings>): void => {
  window.localStorage.setItem(SQUEEZE_ALERTS_KEY, JSON.stringify({ ...DEFAULT_SETTINGS, on: true, ...patch }));
};
const wait = async (ms: number): Promise<void> => {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
};
/** 写完记录后还要多拿一会儿锁，等它放手，下一批才轮得到。 */
const SETTLED_MS = SQUEEZE_ALERTS_CONFIG.ledger.settleMs * 3;

let notes: () => readonly string[] = () => [];
let locks: FakeLocks;
beforeEach(() => {
  vi.useFakeTimers();
  locks = stubLocks();
});
afterEach(() => {
  vi.useRealTimers();
});

async function open(route = "/terminal", services = liveServices()) {
  const { shown } = stubNotification({ permission: "granted" });
  notes = () => shown.map((note) => note.title);
  renderWithApp(<AppRoutes />, { route, services });
  await wait(SQUEEZE_ALERTS_CONFIG.startingMs * 2);
  return { services, shown };
}

/** 服务端跑完第 n 轮，页面拉到。 */
async function round(services: FakeServices, n: number, rows: RoundRows = {}): Promise<void> {
  serverRound(services, n, rows);
  await pull(services, "squeeze");
  await wait(SETTLED_MS);
}

/** 「谁进入了点火阶段」那条提醒的标题。 */
const ignited = (sym: string): string => `${sym}（OKX） 进入${stageName("IGNITE")}`;
const NOVA = ignited("NOVA");

describe("妖币提醒 · 默认关", () => {
  it("总开关关着：开着通知也不提醒，也不往存储里写东西", async () => {
    storePrefs({ sentinelNotify: true });
    const { services } = await open("/squeeze");
    await round(services, 1, { signals: [signalAt(1)] });
    expect(notes()).toEqual([]);
    expect(window.localStorage.getItem(SQUEEZE_ALERTS_KEY)).toBeNull();
  });

  it("总开关关着时停在终端页：不同步妖币块", async () => {
    storePrefs({ sentinelNotify: true });
    const { services } = await open();
    expect(services.syncScope.getState()).not.toContain("squeeze");
  });

  it("总开关开着、但提示音与通知都关着：没有东西会响，也不去同步", async () => {
    storeSettings({});
    const { services } = await open();
    expect(services.syncScope.getState()).not.toContain("squeeze");
  });
});

describe("妖币提醒 · 什么时候响", () => {
  beforeEach(() => {
    storePrefs({ sentinelNotify: true });
  });

  it("停在终端页也提醒：第一份只建基线，进入选定阶段弹一条，写明哪一轮、从哪来、多少分", async () => {
    storeSettings({ stages: ["IGNITE"] });
    const { services, shown } = await open();
    expect(services.syncScope.getState()).toContain("squeeze");
    expect(notes()).toEqual([]);
    await round(services, 1, { signals: [signalAt(1, { score: 77, price: 0.1234 }), signalAt(1, { sym: "OTHER", stage_code: "PUMPING" })] });
    expect(notes()).toEqual([NOVA]);
    expect(shown[0]?.body).toContain(`之前是${stageName("STEALTH")}`);
    expect(shown[0]?.body).toContain("评分 77 · 当时 0.1234");
    // 同一轮再拉一次、下一轮里信号还在清单里：都不重复。
    await round(services, 1, { signals: [signalAt(1)] });
    await round(services, 2, { signals: [signalAt(1)] });
    expect(notes()).toEqual([NOVA]);
  });

  it("关注的标的换阶段就提醒，包括退回观察；别的标的不管", async () => {
    storeSettings({ stages: [], watch: ["NOVA"] });
    const { services } = await open("/squeeze");
    await round(services, 1, { candidates: [candidateAt(1, { stage_code: "WATCH" }), candidateAt(1, { sym: "OTHER" })] });
    expect(notes()).toEqual([`关注的 NOVA（OKX） 换到${stageName("WATCH")}`]);
  });

  it("一轮里太多：前三条单独弹，其余合成一条，点名是哪些", async () => {
    storeSettings({ stages: ["IGNITE"] });
    const { services, shown } = await open();
    const signals = ["A1", "A2", "A3", "A4", "A5"].map((sym, i) => signalAt(1, { sym, score: 90 - i }));
    await round(services, 1, { signals });
    expect(notes()).toEqual([ignited("A1"), ignited("A2"), ignited("A3"), "妖币提醒"]);
    expect(shown[3]?.body).toBe("另有 2 条：A4、A5");
  });

  it("页面在后台：照样同步、照样提醒", async () => {
    storeSettings({});
    const visibility = vi.spyOn(document, "visibilityState", "get").mockReturnValue("visible");
    const { services } = await open("/squeeze");
    visibility.mockReturnValue("hidden");
    act(() => {
      document.dispatchEvent(new Event("visibilitychange"));
    });
    await wait(APP_CONFIG.sync.backgroundAfterMs);
    expect([...services.syncScope.getState()].sort()).toEqual(["chain_sentinels", "sentinels", "squeeze"]);
    await round(services, 1, { signals: [signalAt(1)] });
    expect(notes()).toEqual([NOVA]);
    visibility.mockReturnValue("visible");
    act(() => {
      document.dispatchEvent(new Event("visibilitychange"));
    });
    await wait(SETTLED_MS);
    expect(notes()).toEqual([NOVA]);
  });
});

describe("妖币提醒 · 不重复、不漏", () => {
  beforeEach(() => {
    storePrefs({ sentinelNotify: true });
    storeSettings({ stages: ["IGNITE", "PUMPING"] });
  });

  it("断线期间漏掉的几轮：恢复后各提醒一次；太久以前的不再补", async () => {
    const { services } = await open();
    services.replies.squeeze = new ApiError(0, "network", "断网");
    await pull(services, "squeeze");
    const longGone = SQUEEZE_ALERTS_CONFIG.lateMaxMs / ROUND_MS + 5;
    await round(services, longGone, { signals: [signalAt(longGone - 1, { sym: "LATE" }), signalAt(1, { sym: "STALE" })] });
    expect(notes()).toEqual([ignited("LATE")]);
  });

  it("断线期间打开页面：等到第一份真正取到的数据才建基线", async () => {
    const services = liveServices({ squeeze: new ApiError(0, "network", "断网") });
    await open("/terminal", services);
    await round(services, 1, { signals: [signalAt(1)] });
    expect(notes()).toEqual([]);
    await round(services, 2, { signals: [signalAt(2, { sym: "NEXT" }), signalAt(1)] });
    expect(notes()).toEqual([ignited("NEXT")]);
  });

  it("断着网时打开提醒：手上离开前的旧数据不当基线，恢复后不把离开期间的变化当成刚发生的", async () => {
    storeSettings({ on: false });
    const services = liveServices();
    await open("/squeeze", services);
    act(() => {
      screen.getByRole("link", { name: "BTC 终端" }).click();
    });
    await wait(SETTLED_MS);
    services.replies.squeeze = new ApiError(0, "network", "断网");
    storeSettings({});
    act(() => {
      window.dispatchEvent(new StorageEvent("storage", { key: SQUEEZE_ALERTS_KEY }));
    });
    await wait(SQUEEZE_ALERTS_CONFIG.startingMs * 2);
    await round(services, 2, { signals: [signalAt(1)] });
    expect(notes()).toEqual([]);
    await round(services, 3, { signals: [signalAt(3, { sym: "NEXT" }), signalAt(1)] });
    expect(notes()).toEqual([ignited("NEXT")]);
  });

  it("排队等锁的时候用户关掉了提醒：轮到时不再弹", async () => {
    const { services } = await open("/squeeze");
    const release = locks.holdElsewhere(SQUEEZE_ALERTS_CONFIG.ledger.lock);
    await wait(0);
    await round(services, 1, { signals: [signalAt(1)] });
    expect(notes()).toEqual([]);
    storeSettings({ on: false });
    act(() => {
      window.dispatchEvent(new StorageEvent("storage", { key: SQUEEZE_ALERTS_KEY }));
    });
    release();
    await wait(SETTLED_MS);
    expect(notes()).toEqual([]);
    expect(window.localStorage.getItem(LEDGER_KEY)).toBeNull();
  });

  it("快照倒退再回来：都不响；之后的新变化照响", async () => {
    const { services } = await open();
    await round(services, 2, { signals: [signalAt(1)] });
    await round(services, -3, { signals: [signalAt(-4, { sym: "OLD" })] });
    await round(services, 2, { signals: [signalAt(1)] });
    expect(notes()).toEqual([NOVA]);
    await round(services, 3, { signals: [signalAt(3, { sym: "NEXT" }), signalAt(1)] });
    expect(notes()).toEqual([NOVA, ignited("NEXT")]);
  });

  it("电脑休眠后醒来：睡着时错过的补一次，不重复", async () => {
    const visibility = vi.spyOn(document, "visibilityState", "get").mockReturnValue("hidden");
    const { services } = await open("/squeeze");
    await wait(APP_CONFIG.sync.backgroundAfterMs * 2);
    vi.setSystemTime(Date.now() + 3 * ROUND_MS);
    serverRound(services, 3, { signals: [signalAt(2)] });
    visibility.mockReturnValue("visible");
    act(() => {
      document.dispatchEvent(new Event("visibilitychange"));
    });
    await wait(SETTLED_MS);
    expect(notes()).toEqual([NOVA]);
    await round(services, 4, { signals: [signalAt(2)] });
    expect(notes()).toEqual([NOVA]);
  });

  it("静音一阵再恢复：静音期间的不补响，恢复之后的照响", async () => {
    const { services } = await open("/squeeze");
    const status = () => within(screen.getByRole("banner")).getByRole("button", { name: /^提醒/ });
    act(() => {
      status().click();
    });
    await round(services, 1, { signals: [signalAt(1)] });
    act(() => {
      status().click();
    });
    await wait(SETTLED_MS);
    expect(notes()).toEqual(["通知已开启"]);
    await round(services, 2, { signals: [signalAt(2, { sym: "NEXT" }), signalAt(1)] });
    expect(notes()).toEqual(["通知已开启", ignited("NEXT")]);
  });

  it("从别的页面回来才打开的提醒：离开期间的变化属于基线，不响", async () => {
    storeSettings({ on: false });
    const services = liveServices();
    await open("/squeeze", services);
    act(() => {
      screen.getByRole("link", { name: "BTC 终端" }).click();
    });
    await wait(SETTLED_MS);
    serverRound(services, 2, { signals: [signalAt(1)] });
    storeSettings({});
    act(() => {
      window.dispatchEvent(new StorageEvent("storage", { key: SQUEEZE_ALERTS_KEY }));
    });
    await wait(SQUEEZE_ALERTS_CONFIG.startingMs * 2);
    expect(services.blockStore.getState().squeeze.envelope?.payload.run.started_ms).toBe(roundMs(2));
    expect(notes()).toEqual([]);
    await round(services, 3, { signals: [signalAt(3, { sym: "NEXT" }), signalAt(1)] });
    expect(notes()).toEqual([ignited("NEXT")]);
  });

  it("退出登录、换一个账号登录：停下并重新建基线，两边的变化不会串着响", async () => {
    const { services } = await open("/squeeze");
    act(() => {
      screen.getByRole("button", { name: "退出" }).click();
    });
    await wait(SETTLED_MS);
    serverRound(services, 1, { signals: [signalAt(1)] });
    services.setAuthed(true);
    vi.useRealTimers();
    await userEvent.type(screen.getByLabelText(/订阅码/), "DEMO-1");
    await userEvent.click(screen.getByRole("button", { name: "登录" }));
    await waitFor(() => {
      expect(services.blockStore.getState().squeeze.envelope?.payload.run.started_ms).toBe(roundMs(1));
    });
    expect(notes()).toEqual([]);
    serverRound(services, 2, { signals: [signalAt(2, { sym: "NEXT" }), signalAt(1)] });
    await pull(services, "squeeze");
    await waitFor(() => {
      expect(notes()).toEqual([ignited("NEXT")]);
    });
  });

  it("历史回放里不提醒；退出回放后重新建基线，不补响", async () => {
    vi.useRealTimers();
    const { shown } = stubNotification({ permission: "granted" });
    const { services } = renderReplay({ route: `/squeeze?at=${AT}` });
    await screen.findByRole("region", { name: "历史回放" });
    serverRound(services, 1, { signals: [signalAt(1)] });
    await userEvent.click(screen.getByRole("button", { name: "回到实时" }));
    await waitFor(() => {
      expect(services.blockStore.getState().squeeze.envelope?.payload.run.started_ms).toBe(roundMs(1));
    });
    expect(shown).toEqual([]);
    serverRound(services, 2, { signals: [signalAt(2, { sym: "NEXT" }), signalAt(1)] });
    await pull(services, "squeeze");
    await waitFor(() => {
      expect(shown.map((note) => note.title)).toEqual([ignited("NEXT")]);
    });
  });
});

describe("妖币提醒 · 两个标签页", () => {
  /** 与浏览器一致：值真的变了才派发 storage 事件。 */
  const shared: PrefsStorage = {
    getItem: (key) => window.localStorage.getItem(key),
    setItem: (key, value) => {
      if (window.localStorage.getItem(key) === value) return;
      window.localStorage.setItem(key, value);
      window.dispatchEvent(new StorageEvent("storage", { key }));
    },
  };

  it("别的标签页已经响过、还没弹：这边只补通知，不再响", async () => {
    storePrefs({ sentinelSound: true, sentinelNotify: true });
    storeSettings({ stages: ["IGNITE"] });
    const audio = stubAudioContext();
    const { services } = await open("/squeeze");
    act(() => {
      window.dispatchEvent(new Event("pointerdown"));
    });
    await wait(0);
    const id = `okx:NOVA:IGNITE:${roundMs(1)}`;
    window.localStorage.setItem(LEDGER_KEY, JSON.stringify([{ id, ms: services.nowMs(), rung: true, shown: false }]));
    await round(services, 1, { signals: [signalAt(1)] });
    expect(notes()).toEqual([NOVA]);
    expect(audio.oscillators).toHaveLength(0);
    await round(services, 2, { signals: [signalAt(2, { sym: "NEXT" }), signalAt(1)] });
    expect(audio.oscillators).toHaveLength(APP_CONFIG.alerts.beep.freqsHz.length);
  });

  it("同一次换阶段只响一声、只弹一条；先响的那个关掉后，另一个才收到同一份数据也不再响", async () => {
    window.localStorage.setItem(PREFS_KEY, JSON.stringify({ theme: "dark", scale: 2, sentinelSound: true, sentinelNotify: true }));
    storeSettings({ stages: ["IGNITE"] });
    const audio = stubAudioContext();
    const { shown } = stubNotification({ permission: "granted" });
    const tab = async () => {
      const services: FakeServices = { ...fakeServices(), storage: shared };
      const view = renderWithApp(<AppRoutes />, { route: "/squeeze", services });
      await wait(SQUEEZE_ALERTS_CONFIG.startingMs * 2);
      return { services, close: view.unmount };
    };
    const [first, second] = [await tab(), await tab()];
    const beep = APP_CONFIG.alerts.beep.freqsHz.length;
    // 两边都点过页面，都能出声：谁来响由标签页锁决定。
    act(() => {
      window.dispatchEvent(new Event("pointerdown"));
    });
    await wait(0);
    expect(audio.contexts).toHaveLength(2);
    expect(audio.oscillators).toHaveLength(0);

    for (const { services } of [first, second]) serverRound(services, 1, { signals: [signalAt(1)] });
    await act(async () => {
      await Promise.all([second, first].map(({ services }) => services.blockStore.refresh("squeeze")));
    });
    await wait(SETTLED_MS);
    expect(shown.map((note) => note.title)).toEqual([NOVA]);
    expect(audio.oscillators).toHaveLength(beep);

    await round(first.services, 2, { signals: [signalAt(2, { sym: "NEXT" }), signalAt(1)] });
    expect(audio.oscillators).toHaveLength(beep * 2);
    first.close();
    await wait(SETTLED_MS);
    await round(second.services, 2, { signals: [signalAt(2, { sym: "NEXT" }), signalAt(1)] });
    expect(audio.oscillators).toHaveLength(beep * 2);
    expect(shown).toHaveLength(2);

    await round(second.services, 3, { signals: [signalAt(3, { sym: "THIRD" })] });
    expect(audio.oscillators).toHaveLength(beep * 3);
    expect(shown).toHaveLength(3);
  });
});
