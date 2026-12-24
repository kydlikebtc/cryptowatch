import { beforeEach, describe, expect, it } from "vitest";

import { createStore } from "../../lib/store.ts";
import { blockFixture } from "../../test/fixtures.ts";
import { createStageController, wheelFactor, wheelPixels } from "./controller.ts";
import type { StageController } from "./controller.ts";
import { computeLayout } from "./geometry/layout.ts";
import { initialViewport, priceDomain } from "./geometry/viewport.ts";
import type { Viewport } from "./geometry/viewport.ts";
import type { Cursor } from "./model/cursor.ts";

const samples = blockFixture("panorama").payload.views;
/** 没有未收盘那一列的视图（刚跨过列边界，或旧快照）。 */
const views = samples.map((row) => ({ ...row, live_candle: null }));
const view = views[3]!;
const layout = computeLayout({ width: 1200, scale: 1, show: { liq: true, pos: true, lanes: true } });
const { main, axis } = layout;
const MID = { x: main.x + main.width / 2, y: main.y + main.height / 2 };

function setup() {
  const viewport = createStore<Viewport | null>(null);
  const cursor = createStore<Cursor | null>(null);
  const frames: (() => void)[] = [];
  let commits = 0;
  viewport.subscribe(() => {
    commits += 1;
  });
  const frame = {
    request: (callback: () => void) => frames.push(callback),
    cancel: (id: number) => {
      frames.splice(id - 1, 1);
    },
  };
  const controller = createStageController({ viewport, cursor, frame });
  controller.setGeometry({ layout, view });
  const flush = (): void => {
    for (const callback of frames.splice(0)) callback();
  };
  return { controller, viewport, cursor, frames, flush, commits: () => commits };
}

let stage: ReturnType<typeof setup>;
let controller: StageController;
beforeEach(() => {
  stage = setup();
  controller = stage.controller;
});

const wheel = (patch: Partial<Parameters<StageController["wheel"]>[0]>) =>
  controller.wheel({ ...MID, deltaX: 0, deltaY: 0, deltaMode: 0, shiftKey: false, atMs: 0, isPageScroll: false, ...patch });

function span(): number {
  const vp = stage.viewport.getState()!;
  return vp.x1 - vp.x0;
}

describe("滚轮换算", () => {
  it("按行 / 按页上报的折算成像素；单次倍数有上限", () => {
    expect([wheelPixels(3, 0), wheelPixels(3, 1), wheelPixels(1, 2)]).toEqual([3, 48, 320]);
    expect(wheelFactor(-10_000)).toBeCloseTo(1.6, 9);
    expect(wheelFactor(10_000)).toBeCloseTo(1 / 1.6, 9);
    expect(wheelFactor(0)).toBe(1);
  });
});

describe("按帧合并", () => {
  it("一帧内再多事件也只提交一次，结果是累计后的", () => {
    for (let i = 0; i < 20; i += 1) expect(wheel({ deltaY: -10 })).toBe(true);
    expect(stage.frames).toHaveLength(1);
    expect(stage.commits()).toBe(0);
    stage.flush();
    expect(stage.commits()).toBe(1);
    expect(span()).toBeCloseTo(48 / Math.exp(200 * 0.0022), 6);
  });

  it("dispose 取消还没执行的帧", () => {
    wheel({ deltaY: -10 });
    controller.dispose();
    expect(stage.frames).toHaveLength(0);
    controller.dispose();
  });

  it("几何未就绪时一律不处理", () => {
    controller.setGeometry(null);
    expect(wheel({ deltaY: -10 })).toBe(false);
    expect(controller.key("+", false)).toBe(false);
    controller.pointerDown(1, 5, 50);
    controller.pointerMove(1, 9, 50);
    controller.reset();
    expect(stage.frames).toHaveLength(0);
  });
});

describe("滚轮", () => {
  it("已经是全部列时继续往外滚交还给页面", () => {
    expect(wheel({ deltaY: 50 })).toBe(false);
    wheel({ deltaY: -200 });
    expect(wheel({ deltaY: 10 })).toBe(true);
  });

  it("横向滚动与 Shift + 滚轮是平移", () => {
    wheel({ deltaY: -400 });
    stage.flush();
    const before = stage.viewport.getState()!;
    wheel({ deltaX: 80, deltaY: 5 });
    stage.flush();
    const after = stage.viewport.getState()!;
    expect(after.x0).toBeGreaterThan(before.x0);
    expect(span()).toBeCloseTo(before.x1 - before.x0, 9);
    wheel({ deltaY: -80, shiftKey: true });
    stage.flush();
    expect(stage.viewport.getState()!.x0).toBeLessThan(after.x0);
  });

  it("在价格轴上滚动拉伸价格", () => {
    wheel({ x: axis.x + 5, deltaY: -100 });
    stage.flush();
    expect(stage.viewport.getState()!.price).not.toBeNull();
    expect(span()).toBe(48);
  });
});

describe("指针", () => {
  it("没有按下时移动十字光标，离开时收起", () => {
    controller.pointerMove(1, MID.x, MID.y);
    stage.flush();
    expect(stage.cursor.getState()).toMatchObject({ region: "main", col: 24 });
    expect(stage.viewport.getState()).toBeNull();
    controller.leave();
    stage.flush();
    expect(stage.cursor.getState()).toBeNull();
  });

  it("拖动平移：手指指着的列不变；抬起后不再平移", () => {
    controller.zoom(4);
    stage.flush();
    const start = stage.viewport.getState()!;
    controller.pointerDown(1, MID.x, MID.y);
    controller.pointerMove(1, MID.x + main.width / 4, MID.y);
    stage.flush();
    const dragged = stage.viewport.getState()!;
    expect(dragged.x0).toBeCloseTo(start.x0 - 3, 6);
    controller.pointerUp(1);
    controller.pointerMove(1, MID.x, MID.y);
    stage.flush();
    expect(stage.viewport.getState()).toBe(dragged);
    controller.pointerUp(1);
  });

  it("手动价格范围下拖动同时上下平移", () => {
    controller.priceRange(97_000, 3);
    controller.pointerDown(1, MID.x, MID.y);
    controller.pointerMove(1, MID.x, MID.y + main.height / 2);
    stage.flush();
    const price = stage.viewport.getState()!.price!;
    expect(price.lo).toBeCloseTo(97_000 * 0.97 + (97_000 * 0.06) / 2, 4);
    controller.priceRange(97_000, null);
    stage.flush();
    expect(stage.viewport.getState()!.price).toBeNull();
  });

  it("在价格轴上按下拖动是拉伸：往上拖放大", () => {
    controller.pointerDown(1, axis.x + 3, MID.y);
    controller.pointerMove(1, axis.x + 3, MID.y - 60);
    stage.flush();
    const narrow = stage.viewport.getState()!.price!;
    controller.pointerMove(1, axis.x + 3, MID.y + 60);
    stage.flush();
    const wide = stage.viewport.getState()!.price!;
    expect(wide.hi - wide.lo).toBeGreaterThan(narrow.hi - narrow.lo);
  });

  it("两指张开放大、并拢缩小", () => {
    controller.pointerDown(1, MID.x - 50, MID.y);
    controller.pointerDown(2, MID.x + 50, MID.y);
    controller.pointerMove(2, MID.x + 150, MID.y);
    stage.flush();
    expect(span()).toBeCloseTo(24, 6);
    controller.pointerMove(2, MID.x + 50, MID.y);
    stage.flush();
    expect(span()).toBeCloseTo(48, 6);
    controller.pointerUp(2);
    controller.pointerUp(1);
  });

  it("手势被浏览器收走（触屏滑过图去滚页面）：退回按下之前，不留下手动的价格轴", () => {
    controller.zoom(2);
    stage.flush();
    const before = stage.viewport.getState();
    controller.pointerDown(1, MID.x, MID.y);
    controller.pointerMove(1, MID.x + 3, MID.y - 25);
    stage.flush();
    expect(stage.viewport.getState()?.price).not.toBeNull();
    controller.pointerCancel(1);
    stage.flush();
    expect(stage.viewport.getState()).toEqual(before);
    // 收走之后再来的移动只移光标
    controller.pointerMove(1, MID.x, MID.y - 80);
    stage.flush();
    expect(stage.viewport.getState()).toEqual(before);
  });

  it("捏合后松开一指，剩下的那指接着横拖：价格轴不转手动、不跳", () => {
    controller.pointerDown(1, MID.x - 50, MID.y - 60);
    controller.pointerDown(2, MID.x + 50, MID.y + 60);
    controller.pointerMove(2, MID.x + 80, MID.y + 60);
    controller.pointerUp(1);
    controller.pointerMove(2, MID.x + 70, MID.y + 62);
    stage.flush();
    expect(stage.viewport.getState()?.price).toBeNull();
  });
});

describe("键盘", () => {
  it("方向键移光标，移出窗口时跟着平移", () => {
    controller.zoom(4);
    expect(controller.key("ArrowLeft", false)).toBe(true);
    stage.flush();
    expect(stage.cursor.getState()).toMatchObject({ source: "keyboard" });
    for (let i = 0; i < 20; i += 1) controller.key("ArrowLeft", false);
    stage.flush();
    const { col } = stage.cursor.getState()!;
    const vp = stage.viewport.getState()!;
    expect(col!).toBeGreaterThanOrEqual(Math.floor(vp.x0));
    expect(vp.x0).toBeLessThan(18);
  });

  it("Shift + 左右平移，+ / − 缩放，0 复位，Esc 收起光标", () => {
    controller.key("+", false);
    controller.key("Shift", true);
    stage.flush();
    expect(span()).toBeCloseTo(48 / 1.3, 6);
    const before = stage.viewport.getState()!.x0;
    controller.key("ArrowLeft", true);
    stage.flush();
    expect(stage.viewport.getState()!.x0).toBeLessThan(before);
    controller.key("ArrowRight", true);
    controller.key("-", false);
    controller.key("0", false);
    stage.flush();
    expect(span()).toBe(48);
    controller.key("ArrowUp", false);
    expect(controller.key("Escape", false)).toBe(true);
    stage.flush();
    expect(stage.cursor.getState()).toBeNull();
    expect(controller.key("Escape", false)).toBe(false);
    expect(controller.key("a", false)).toBe(false);
  });

  it("没有价格轴（没有 K 线）时方向键不处理，鼠标不出光标", () => {
    controller.setGeometry({ layout, view: { ...view, candles: [] } });
    expect(controller.key("ArrowLeft", false)).toBe(false);
    controller.pointerMove(1, MID.x, MID.y);
    controller.pointerDown(1, axis.x + 3, MID.y);
    controller.pointerMove(1, axis.x + 3, MID.y - 30);
    stage.flush();
    expect(stage.cursor.getState()).toBeNull();
    expect(stage.viewport.getState()).toBeNull();
    controller.pointerUp(1);
    controller.pointerDown(2, MID.x, MID.y);
    controller.pointerMove(2, MID.x + 5, MID.y + 5);
    expect(stage.frames).toHaveLength(0);
  });
});

describe("换数据时的光标", () => {
  const push = (next: typeof view): void => {
    // 与组件一致：旧几何先置空，再给新的
    controller.setGeometry(null);
    controller.setGeometry({ layout, view: next });
  };

  it("切换视图后立即收起，不留到下一帧", () => {
    controller.setGeometry({ layout, view: views[5]! });
    controller.key("ArrowLeft", false);
    stage.flush();
    expect(stage.cursor.getState()).toMatchObject({ col: 83 });
    push(view);
    expect(stage.cursor.getState()).toBeNull();
  });

  it("同一视图右移一列时列号减一；还没提交的草稿一起换算", () => {
    controller.key("ArrowLeft", false);
    stage.flush();
    const { col } = stage.cursor.getState()!;
    push({ ...view, start_ms: view.start_ms + view.col_ms });
    expect(stage.cursor.getState()).toMatchObject({ col: col! - 1 });
    controller.key("ArrowLeft", false);
    push({ ...view, start_ms: view.start_ms + 2 * view.col_ms });
    stage.flush();
    expect(stage.cursor.getState()).toMatchObject({ col: col! - 3 });
  });
});

describe("按钮", () => {
  it("reset 恢复整个视图与自适应价格；换视图后草稿自动复位", () => {
    controller.zoom(3);
    controller.priceRange(97_000, 10);
    controller.reset();
    stage.flush();
    expect(stage.viewport.getState()).toMatchObject({ x0: 0, x1: 48, price: null });
    controller.zoom(3);
    stage.flush();
    controller.setGeometry({ layout, view: views[5]! });
    controller.zoom(1);
    stage.flush();
    expect(stage.viewport.getState()).toMatchObject({ viewId: "7d", x0: 0, x1: 84 });
  });
});

describe("缩到头再连滚，换到更长的周期", () => {
  const out = (atMs: number, patch: Partial<Parameters<StageController["wheel"]>[0]> = {}) => wheel({ deltaY: 100, atMs, ...patch });
  let switched: string[] = [];
  beforeEach(() => {
    switched = [];
    controller.setWiden((id) => switched.push(id));
  });

  it("连滚三次换一档，这几次页面都不动", () => {
    expect([out(0), out(100)]).toEqual([true, true]);
    expect(switched).toEqual([]);
    expect(out(200)).toBe(true);
    expect(switched).toEqual(["72h"]);
    expect(stage.frames).toHaveLength(0);
  });

  it("还没缩到头的那几次不算", () => {
    wheel({ deltaY: -200 });
    stage.flush();
    for (const at of [0, 100, 200]) out(at);
    stage.flush();
    expect(span()).toBe(48);
    out(300);
    const early = [...switched];
    for (const at of [400, 500, 600]) out(at);
    expect([early, switched]).toEqual([[], ["72h"]]);
  });

  it.each<[string, () => void]>([
    ["往里滚", () => { wheel({ deltaY: -1, atMs: 150 }); wheel({ deltaY: 1, atMs: 160 }); }],
    ["按键", () => { controller.key("Escape", false); }],
    ["按下拖动", () => { controller.pointerDown(1, MID.x, MID.y); controller.pointerUp(1); }],
    ["按钮缩放", () => { controller.zoom(1 / 1.3); }],
  ])("中间%s就重新数", (_name, interrupt) => {
    out(0);
    out(100);
    interrupt();
    stage.flush();
    out(200);
    expect(switched).toEqual([]);
  });

  it("横滚、Shift + 滚轮、在价格轴上滚都不算", () => {
    for (const at of [0, 100, 200, 300]) {
      out(at, { deltaX: 200 });
      out(at, { shiftKey: true });
      out(at, { x: axis.x + 5 });
    }
    expect(switched).toEqual([]);
  });

  it("滚整页时经过图上：不换周期，页面照常滚", () => {
    for (const at of [0, 100, 200, 300]) expect(out(at, { isPageScroll: true })).toBe(false);
    expect(switched).toEqual([]);
  });

  it("已经是 7 天：没有更长的，交还给页面", () => {
    controller.setGeometry({ layout, view: views[5]! });
    for (const at of [0, 100, 200, 300]) expect(out(at)).toBe(false);
    expect(switched).toEqual([]);
  });
});

describe("自适应价格轴下的拖动", () => {
  const drag = (...moves: readonly (readonly [number, number])[]) => {
    controller.pointerDown(1, MID.x, MID.y);
    for (const [dx, dy] of moves) controller.pointerMove(1, MID.x + dx, MID.y + dy);
    controller.pointerUp(1);
    stage.flush();
  };
  const auto = priceDomain(initialViewport(view), view)!;

  it("第一次上下拖：以当前范围转手动，再按拖过的距离平移，按住的价位跟着手指走", () => {
    drag([0, 5], [0, 30], [0, 42]);
    const { price } = stage.viewport.getState()!;
    const shift = (42 / main.height) * (auto.hi - auto.lo);
    expect(price!.hi - price!.lo).toBeCloseTo(auto.hi - auto.lo, 6);
    expect(price!.lo).toBeCloseTo(auto.lo + shift, 6);
  });

  it("刚好拖满 8 像素才转，差一点不转", () => {
    drag([0, 7]);
    expect(stage.viewport.getState()?.price ?? null).toBeNull();
    drag([0, 8]);
    expect(stage.viewport.getState()!.price).not.toBeNull();
  });

  it("左右平移时手抖不会锁住价格轴", () => {
    wheel({ deltaY: -400 });
    stage.flush();
    const before = stage.viewport.getState()!;
    drag([40, 6], [90, 20]);
    const after = stage.viewport.getState()!;
    expect(after.price).toBeNull();
    expect(after.x0).toBeLessThan(before.x0);
  });
});

describe("带未收盘那一列的视图", () => {
  it("看全图时包含它，滚到头也以它为界", () => {
    controller.setGeometry({ layout, view: samples[3]! });
    wheel({ deltaY: -400 });
    wheel({ deltaY: 400 });
    stage.flush();
    expect(stage.viewport.getState()).toMatchObject({ x0: 0, x1: 49 });
  });
});
