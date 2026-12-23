import { act, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { rawFixture } from "../../../test/fixtures.ts";
import { installFakeCanvas } from "../testing/fakeCanvas.ts";
import { mountPerfPage } from "./mount.tsx";
import type { Mounted } from "./mount.tsx";
import { createPerfServices } from "./perfServices.ts";
import { PERF_BLOCKS, worstCaseEnvelopes } from "./worstCase.ts";
import type { RawEnvelopes } from "./worstCase.ts";

const raw = Object.fromEntries(PERF_BLOCKS.map((name) => [name, rawFixture(name)])) as RawEnvelopes;

afterEach(() => {
  vi.restoreAllMocks();
});

async function mount(): Promise<Mounted> {
  const container = document.createElement("div");
  document.body.append(container);
  return act(() => mountPerfPage({ container, raw, storage: window.localStorage }));
}

describe("性能测量页", () => {
  it("渲染真正的卡片；探针能计帧、能触发三种整图重绘；收尾时清理干净", async () => {
    const made = installFakeCanvas();
    const { probe, dispose } = await mount();
    expect(screen.getByRole("application")).toBeInTheDocument();
    expect(window.__panorama).toBe(probe);
    const cleared = (): number => made.reduce((sum, context) => sum + context.of("clearRect").length, 0);

    probe.startFrames();
    probe.startFrames();
    for (const trigger of ["theme", "scale", "block"] as const) {
      const before = cleared();
      await act(async () => {
        expect(await probe.repaint(trigger)).toBeGreaterThan(0);
      });
      // 热图、K 线、清算带、持仓带、时间泳道都重画了。
      expect(cleared() - before, trigger).toBeGreaterThanOrEqual(5);
    }
    const { durations, longFrames } = probe.stopFrames();
    expect(durations.length).toBeGreaterThan(0);
    expect(durations.every((ms) => ms > 0)).toBe(true);
    // jsdom 不支持长帧观察：给 null，不冒充「没有长帧」。
    expect(longFrames).toBeNull();
    act(dispose);
    expect(window.__panorama).toBeUndefined();
    expect(screen.queryByRole("application")).not.toBeInTheDocument();
  });

  it("支持长帧观察的浏览器会一并给出长帧", async () => {
    installFakeCanvas();
    vi.stubGlobal("PerformanceObserver", class {
      static supportedEntryTypes = ["long-animation-frame"];
      observe = vi.fn();
      disconnect = vi.fn();
      takeRecords = () => [{ startTime: 5, duration: 80, blockingDuration: 30 }, { startTime: 9, duration: 60 }];
    });
    const { probe, dispose } = await mount();
    probe.startFrames();
    expect(probe.stopFrames().longFrames).toEqual([
      { atMs: 5, durationMs: 80, blockingMs: 30 },
      { atMs: 9, durationMs: 60, blockingMs: 0 },
    ]);
    act(dispose);
  });
});

describe("测量用服务", () => {
  it("只供全景图的块；时间从样例生成时刻往前走；不提供登录", async () => {
    let clock = 1_000;
    const envelopes = worstCaseEnvelopes(raw);
    const services = createPerfServices(envelopes, window.localStorage, () => clock);
    expect(services.nowMs()).toBe(envelopes.panorama.generated_ms + 1_000);
    clock += 250;
    expect(services.nowMs()).toBe(envelopes.panorama.generated_ms + 1_250);
    await services.reload();
    expect(await services.blockStore.refresh("core")).toBe("no_data");
    const first = services.blockStore.getState().panorama.envelope;
    services.prepare();
    await services.reload();
    const second = services.blockStore.getState().panorama.envelope;
    expect(second).not.toBe(first);
    expect(second).toEqual(first);
    await expect(services.auth.fetchMe()).rejects.toThrow("不提供登录");
    services.priceFeed.retain()();
    services.startSync()();
  });
});
