import { act, renderHook } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { fakeServices } from "../test/render.tsx";
import { useNow } from "./hooks.ts";
import { ServicesContext } from "./servicesContext.ts";
import type { AppServices } from "./servicesContext.ts";

const TICK_MS = 15_000;
const LIVE_MS = 1_797_674_400_000;
const PAST_MS = LIVE_MS - 86_400_000;

/** 可以中途换掉服务（进入 / 退出回放时发生的事），并记下每次渲染读到的时刻。 */
function setup(initial: AppServices) {
  let services = initial;
  const seen: number[] = [];
  const hook = renderHook(
    () => {
      const now = useNow(TICK_MS);
      seen.push(now);
      return now;
    },
    {
      wrapper: ({ children }: { readonly children: ReactNode }) => (
        <ServicesContext value={services}>{children}</ServicesContext>
      ),
    },
  );
  const swap = (next: AppServices): void => {
    services = next;
    seen.length = 0;
    hook.rerender();
  };
  return { hook, seen, swap };
}

function tick(ms: number): void {
  act(() => {
    vi.advanceTimersByTime(ms);
  });
}

beforeEach(() => {
  vi.useFakeTimers();
});
afterEach(() => {
  vi.useRealTimers();
});

describe("useNow", () => {
  it("每隔 tickMs 更新一次，两拍之间保持不变", () => {
    const services = fakeServices({ nowMs: LIVE_MS });
    const { hook } = setup(services);
    expect(hook.result.current).toBe(LIVE_MS);
    services.clock.nowMs += TICK_MS;
    tick(TICK_MS - 1);
    expect(hook.result.current).toBe(LIVE_MS);
    tick(1);
    expect(hook.result.current).toBe(LIVE_MS + TICK_MS);
  });

  it("时钟被换掉（回放换时刻）：提交的画面立刻用新时刻，不等下一拍；换回来也一样", () => {
    const live = fakeServices({ nowMs: LIVE_MS });
    const { hook, seen, swap } = setup(live);
    swap({ ...live, nowMs: () => PAST_MS });
    expect(hook.result.current).toBe(PAST_MS);
    // 旧时刻一次都没有交给调用方：否则会先画出一帧「数据过期」。
    expect(seen).not.toContain(LIVE_MS);

    live.clock.nowMs = LIVE_MS + 1_234;
    swap(live);
    expect(hook.result.current).toBe(LIVE_MS + 1_234);
    expect(seen).not.toContain(PAST_MS);
  });

  it("换了时钟之后，定时更新读的是新时钟", () => {
    const live = fakeServices({ nowMs: LIVE_MS });
    const { hook, swap } = setup(live);
    let past = PAST_MS;
    swap({ ...live, nowMs: () => past });
    past += 5_000;
    tick(TICK_MS);
    expect(hook.result.current).toBe(PAST_MS + 5_000);
  });

  it("换掉的只是别的服务、时钟没变：不重新读时刻", () => {
    const live = fakeServices({ nowMs: LIVE_MS });
    const { hook, swap } = setup(live);
    live.clock.nowMs += 3_000;
    swap({ ...live });
    expect(hook.result.current).toBe(LIVE_MS);
  });
});
