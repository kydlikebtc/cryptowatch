import { describe, expect, it } from "vitest";

import { wheelPixels } from "./controller.ts";
import { createWidenCounter, widerView } from "./widen.ts";

describe("相邻的更长周期", () => {
  it("一档一档往上，最长的没有下一档", () => {
    expect((["1h", "4h", "12h", "24h", "72h", "7d"] as const).map(widerView)).toEqual(["4h", "12h", "24h", "72h", "7d", null]);
  });
});

describe("数连滚", () => {
  // Chrome 一格 100 或 120 像素；Firefox 按行上报，一格 3 行。
  it.each([100, 120, wheelPixels(3, 1)])("鼠标滚三格换一次（一格 %i 像素）", (notch) => {
    const counter = createWidenCounter();
    expect([0, 200, 400].map((at) => counter.push(notch, at))).toEqual(["hold", "hold", "switch"]);
  });

  it("隔 1 秒之内都算连着，超过就重新数", () => {
    const counter = createWidenCounter();
    expect([0, 1_000, 2_000].map((at) => counter.push(100, at))).toEqual(["hold", "hold", "switch"]);
    const slow = createWidenCounter();
    expect([0, 500, 1_501, 1_600, 1_700].map((at) => slow.push(100, at))).toEqual(["hold", "hold", "hold", "hold", "switch"]);
  });

  it("触控板的小位移攒够才算一次", () => {
    const counter = createWidenCounter();
    const steps = Array.from({ length: 15 }, (_, index) => counter.push(10, index * 16));
    expect(steps.indexOf("switch")).toBe(11);
  });

  it("换过之后惯性不接着数，停一下才重新开始", () => {
    const counter = createWidenCounter();
    for (const at of [0, 16, 32]) counter.push(100, at);
    const glide = Array.from({ length: 60 }, (_, index) => counter.push(100, 48 + index * 16));
    expect(new Set(glide)).toEqual(new Set(["hold"]));
    const restart = 48 + 59 * 16 + 250;
    expect([0, 100, 200].map((at) => counter.push(100, restart + at))).toEqual(["hold", "hold", "switch"]);
  });

  it("中间有别的操作就重新数；换过之后的停顿要求不会被重置掉", () => {
    const counter = createWidenCounter();
    counter.push(100, 0);
    counter.push(100, 100);
    counter.reset();
    expect([200, 300, 400].map((at) => counter.push(100, at))).toEqual(["hold", "hold", "switch"]);
    counter.reset();
    expect([416, 432, 448].map((at) => counter.push(100, at))).toEqual(["hold", "hold", "hold"]);
  });
});
