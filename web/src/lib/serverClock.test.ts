import { describe, expect, it } from "vitest";

import { createServerClock } from "./serverClock.ts";

const TOLERANCE = { toleranceMs: 5_000 };

function setup(localStart = 1_000_000) {
  let local = localStart;
  const clock = createServerClock({ localNowMs: () => local, ...TOLERANCE });
  return {
    clock,
    tick: (ms: number) => {
      local += ms;
    },
  };
}

describe("createServerClock", () => {
  it("还没有样本时就是本地时间", () => {
    const { clock } = setup();
    expect(clock.nowMs()).toBe(1_000_000);
    expect(clock.offsetMs()).toBe(0);
  });

  it("本地时钟慢了：按服务端时间校正，之后随本地时间流逝", () => {
    const { clock, tick } = setup();
    clock.observe(1_000_000 + 3_600_000);
    expect(clock.nowMs()).toBe(4_600_000);
    tick(15_000);
    expect(clock.nowMs()).toBe(4_615_000);
  });

  it("本地时钟快了同样校正", () => {
    const { clock } = setup();
    clock.observe(1_000_000 - 600_000);
    expect(clock.nowMs()).toBe(400_000);
  });

  it("偏差在容差内不校正（Date 头只有秒级精度，再加网络延迟）", () => {
    const { clock } = setup();
    clock.observe(1_000_000 - 4_999);
    expect(clock.nowMs()).toBe(1_000_000);
    expect(clock.offsetMs()).toBe(0);
  });

  it("时钟被改回来后撤销校正", () => {
    const { clock } = setup();
    clock.observe(1_000_000 + 3_600_000);
    clock.observe(1_000_000 + 100);
    expect(clock.nowMs()).toBe(1_000_000);
  });

  it("忽略非法样本", () => {
    const { clock } = setup();
    clock.observe(Number.NaN);
    clock.observe(-1);
    expect(clock.nowMs()).toBe(1_000_000);
  });
});
