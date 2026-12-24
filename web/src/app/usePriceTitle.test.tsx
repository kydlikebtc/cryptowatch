import { act, render } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { APP_CONFIG } from "../config.ts";
import type { PriceTick } from "../contract/index.ts";
import { ReplayContext } from "../features/replay/replayContext.ts";
import type { ReplayApi } from "../features/replay/replayContext.ts";
import { FIXTURE_NOW_MS, fakeServices } from "../test/render.tsx";
import type { FakeServices } from "../test/render.tsx";
import { ServicesContext } from "./servicesContext.ts";
import { usePriceTitle } from "./usePriceTitle.ts";

const ORIGINAL = "加密交易台";
const { minIntervalMs } = APP_CONFIG.priceTitle;

function Probe() {
  usePriceTitle();
  return null;
}

function tick(price: number, afterMs = 0): PriceTick {
  return { symbol: "BTC", price, ts_ms: FIXTURE_NOW_MS + afterMs };
}

const REPLAY: ReplayApi = { atMs: 1, enter: vi.fn(), moveTo: vi.fn(), exit: vi.fn() };

function mount(services: FakeServices, replaying = false) {
  const probe = (
    <ServicesContext value={services}>
      <Probe />
    </ServicesContext>
  );
  return render(replaying ? <ReplayContext value={REPLAY}>{probe}</ReplayContext> : probe);
}

/** 时钟与定时器一起往前走。 */
function pass(services: FakeServices, ms: number): void {
  act(() => {
    services.clock.nowMs += ms;
    vi.advanceTimersByTime(ms);
  });
}

beforeEach(() => {
  vi.useFakeTimers();
  document.title = ORIGINAL;
});

afterEach(() => {
  vi.useRealTimers();
  document.title = "";
});

describe("标签页标题显示现价", () => {
  it("还没有价格时保持原标题；来了新价立刻写上", () => {
    const services = fakeServices();
    mount(services);
    expect(document.title).toBe(ORIGINAL);
    pass(services, minIntervalMs);
    services.priceStore.apply(tick(98_450.4, 1_000));
    expect(document.title).toBe("98,450 · 加密交易台");
  });

  it("价格跳得再快，也最多每秒改一次", () => {
    const services = fakeServices({ price: tick(98_450) });
    mount(services);
    services.priceStore.apply(tick(98_460, 100));
    services.priceStore.apply(tick(98_470, 200));
    expect(document.title).toBe("98,450 · 加密交易台");
    pass(services, minIntervalMs);
    expect(document.title).toBe("98,470 · 加密交易台");
  });

  it("太久没有新价：前面加「延迟」；恢复后去掉", () => {
    const services = fakeServices({ price: tick(98_450) });
    mount(services);
    pass(services, APP_CONFIG.terminal.price.staleMs + minIntervalMs);
    expect(document.title).toBe("延迟 98,450 · 加密交易台");
    services.priceStore.apply(tick(98_500, 12_000));
    pass(services, minIntervalMs);
    expect(document.title).toBe("98,500 · 加密交易台");
  });

  it("页面在后台、周期定时器被浏览器压住：停价后仍按时改成「延迟」，不把旧价当现价", () => {
    // 后台标签页里重复的定时器一分钟才跑一次；这里让它完全不跑，只留一次性的。
    vi.useRealTimers();
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "performance"] });
    const services = fakeServices({ price: tick(98_450) });
    const { unmount } = mount(services);
    pass(services, 2_000);
    services.priceStore.apply(tick(98_470, 2_000));
    expect(document.title).toBe("98,470 · 加密交易台");
    pass(services, APP_CONFIG.terminal.price.staleMs + minIntervalMs);
    expect(document.title).toBe("延迟 98,470 · 加密交易台");
    unmount();
    expect(vi.getTimerCount()).toBe(0);
  });

  it("后台里刚打开就没再来过新价：同样按时改成「延迟」", () => {
    vi.useRealTimers();
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "performance"] });
    const services = fakeServices({ price: tick(98_450) });
    mount(services);
    pass(services, APP_CONFIG.terminal.price.staleMs + minIntervalMs);
    expect(document.title).toBe("延迟 98,450 · 加密交易台");
  });

  it("回放时只写「回放」，不拿历史价格冒充现价", () => {
    mount(fakeServices({ price: tick(98_450) }), true);
    expect(document.title).toBe("回放 · 加密交易台");
  });

  it("离开（退出登录）后恢复原标题，不再改动", () => {
    const services = fakeServices({ price: tick(98_450) });
    const { unmount } = mount(services);
    unmount();
    expect(document.title).toBe(ORIGINAL);
    services.priceStore.apply(tick(99_000, 5_000));
    pass(services, 5_000);
    expect(document.title).toBe(ORIGINAL);
  });

  it("只是看价格，不算使用者：不会让没有价格的页面开始轮询", () => {
    const services = fakeServices();
    mount(services);
    expect(services.priceFeed.retain).not.toHaveBeenCalled();
  });
});
