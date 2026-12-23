import { vi } from "vitest";

import type { Ctx } from "../paint/surface.ts";

/** 只在测试里用：记录绘制调用的二维画布上下文（jsdom 没有画布实现）。 */

export interface Call {
  readonly op: string;
  readonly args: readonly unknown[];
  readonly fill: unknown;
  readonly stroke: unknown;
  readonly alpha: number;
}

const OPS = [
  "setTransform", "clearRect", "save", "restore", "beginPath", "closePath", "rect", "clip", "fillRect",
  "strokeRect", "moveTo", "lineTo", "arc", "fill", "stroke", "setLineDash",
] as const;

export interface FakeContext {
  readonly ctx: Ctx;
  readonly calls: Call[];
  readonly of: (op: (typeof OPS)[number]) => readonly Call[];
}

export function fakeContext(): FakeContext {
  const calls: Call[] = [];
  const state = { fillStyle: "", strokeStyle: "", globalAlpha: 1, lineWidth: 1 };
  const methods = OPS.map((op) => [
    op,
    (...args: unknown[]) => {
      calls.push({ op, args, fill: state.fillStyle, stroke: state.strokeStyle, alpha: state.globalAlpha });
    },
  ]);
  const ctx = Object.assign(state, Object.fromEntries(methods)) as unknown as Ctx;
  return { ctx, calls, of: (op) => calls.filter((call) => call.op === op) };
}

/** 让页面里的每张画布都拿到各自的记录型上下文；返回按出现顺序排列的上下文。 */
export function installFakeCanvas(): readonly FakeContext[] {
  const made: FakeContext[] = [];
  const byCanvas = new WeakMap<HTMLCanvasElement, FakeContext>();
  vi.stubGlobal("CanvasRenderingContext2D", vi.fn());
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockImplementation(function (this: HTMLCanvasElement) {
    const known = byCanvas.get(this);
    if (known !== undefined) return known.ctx;
    const fresh = fakeContext();
    byCanvas.set(this, fresh);
    made.push(fresh);
    return fresh.ctx;
  });
  return made;
}
