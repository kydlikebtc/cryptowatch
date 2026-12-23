import { act, fireEvent, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { AnyEnvelope } from "../../contract/index.ts";
import { blockFixture } from "../../test/fixtures.ts";
import { FIXTURE_NOW_MS } from "../../test/render.tsx";
import { installFakeCanvas } from "./testing/fakeCanvas.ts";
import type { FakeContext } from "./testing/fakeCanvas.ts";
import { nextFrame, renderCard, stage } from "./testing/renderCard.tsx";

afterEach(() => {
  vi.restoreAllMocks();
});

/** 自上次清零以来，两张画布（下层热图、上层其余）各清空重画了几块区域。 */
function counter(made: readonly FakeContext[]) {
  const read = () => made.map((context) => context.of("clearRect").length);
  let base = read();
  return {
    delta: () => read().map((count, index) => count - (base[index] ?? 0)),
    reset: () => {
      base = read();
    },
  };
}

async function setup(prefs: Readonly<Record<string, unknown>> = {}) {
  const made = installFakeCanvas();
  const { services } = await renderCard({ prefs });
  const paints = counter(made);
  const push = async (name: "panorama" | "hl_positions" | "liq_est" | "cex_positions" | "ladder") => {
    const envelope = structuredClone(blockFixture(name)) as AnyEnvelope;
    services.replies[name] = { status: "ok", envelope, etag: '"next"' };
    await act(async () => {
      await services.blockStore.refresh(name);
    });
  };
  return { made, services, paints, push };
}

describe("只重绘变化的图层", () => {
  it("首次渲染画出热图与上层的各分区", async () => {
    const { made } = await setup();
    expect(made).toHaveLength(2);
    const [back, front] = made;
    expect(back!.of("fillRect").length).toBeGreaterThan(20);
    expect(front!.of("fillRect").length).toBeGreaterThan(48);
    // 上层的估算带用斜纹、批次用虚线框。
    expect(front!.of("setLineDash").length).toBeGreaterThan(0);
  });

  it("光标移动与现价变动不重绘画布", async () => {
    const { services, paints } = await setup();
    fireEvent.pointerMove(stage(), { clientX: 300, clientY: 150, pointerId: 1, pointerType: "mouse" });
    await nextFrame();
    expect(screen.getByTestId("pano-cursor")).toBeInTheDocument();
    act(() => {
      services.priceStore.apply({ symbol: "BTC", price: 97_500, ts_ms: FIXTURE_NOW_MS });
    });
    expect(paints.delta()).toEqual([0, 0]);
  });

  it("新的叠加块只重画自己的泳道；梯度条目走 SVG，不碰画布", async () => {
    const { paints, push } = await setup();
    await push("liq_est");
    expect(paints.delta()).toEqual([0, 1]);
    paints.reset();
    await push("cex_positions");
    expect(paints.delta()).toEqual([0, 1]);
    paints.reset();
    // HL 块同时供清算地图与成本带。
    await push("hl_positions");
    expect(paints.delta()).toEqual([0, 2]);
    paints.reset();
    await push("ladder");
    expect(paints.delta()).toEqual([0, 0]);
  });

  it("新的全景块重画热图、K 线与时间泳道，不动右侧剖面", async () => {
    const { paints, push } = await setup();
    await push("panorama");
    expect(paints.delta()).toEqual([1, 2]);
  });

  it("一帧里的多次滚轮只重画一次", async () => {
    const { paints } = await setup();
    for (let index = 0; index < 8; index += 1) {
      fireEvent.wheel(stage(), { clientX: 300, clientY: 150, deltaY: -20 });
    }
    expect(paints.delta()).toEqual([0, 0]);
    await nextFrame();
    const [back, front] = paints.delta();
    expect(back).toBe(1);
    // 价格轴随可见 K 线变动，右侧剖面跟着重画：K 线、清算带、持仓带、时间泳道各一次。
    expect(front).toBeLessThanOrEqual(4);
  });

  it("大额成交层画半圆气泡", async () => {
    const { made } = await setup({ heat: "big" });
    expect(made[0]!.of("arc").length).toBeGreaterThan(0);
  });

  it("换主题后每一层都重画", async () => {
    const { paints } = await setup();
    const root = document.documentElement;
    const before = root.dataset["theme"];
    act(() => {
      root.dataset["theme"] = before === "light" ? "dark" : "light";
    });
    await nextFrame();
    expect(paints.delta()).toEqual([1, 4]);
  });
});
