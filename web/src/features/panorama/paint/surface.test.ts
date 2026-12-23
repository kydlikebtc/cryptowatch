import { afterEach, describe, expect, it, vi } from "vitest";

import { setLogSink } from "../../../lib/logger.ts";
import { installFakeCanvas } from "../testing/fakeCanvas.ts";
import { readPalette } from "./palette.ts";
import { contextOf, paintLayer } from "./surface.ts";

const region = { x: 10, y: 20, width: 100, height: 50 };

afterEach(() => {
  vi.restoreAllMocks();
});

describe("画布表面", () => {
  it("没有画布能力时不画、不报错", () => {
    const draw = vi.fn();
    const canvas = document.createElement("canvas");
    expect(contextOf(null)).toBeNull();
    expect(contextOf(canvas)).toBeNull();
    expect(paintLayer(canvas, 2, { id: "heat", region, draw })).toBeNull();
    expect(draw).not.toHaveBeenCalled();
  });

  it("按设备像素比放大；只清空并裁剪到自己的区域", () => {
    const made = installFakeCanvas();
    const draw = vi.fn();
    const ms = paintLayer(document.createElement("canvas"), 2, { id: "heat", region, draw });
    expect(ms).toBeGreaterThanOrEqual(0);
    const [context] = made;
    expect(context!.of("setTransform")[0]!.args).toEqual([2, 0, 0, 2, 0, 0]);
    expect(context!.of("clearRect")[0]!.args).toEqual([9, 19, 102, 52]);
    expect(context!.calls.map((call) => call.op)).toEqual([
      "setTransform", "clearRect", "save", "beginPath", "rect", "clip", "restore",
    ]);
    expect(draw).toHaveBeenCalledWith(context!.ctx);
  });

  it("单层绘制过慢时记一条带上下文的告警", () => {
    installFakeCanvas();
    const events: unknown[] = [];
    setLogSink((entry) => events.push(entry));
    const clock = vi.spyOn(performance, "now");
    clock.mockReturnValueOnce(0).mockReturnValueOnce(40);
    paintLayer(document.createElement("canvas"), 1, { id: "heat", region, draw: () => undefined });
    expect(JSON.stringify(events)).toContain("layer.slow");
    expect(JSON.stringify(events)).toContain('"heat"');
  });
});

describe("调色板", () => {
  it("读主题令牌；缺的用兜底色", () => {
    const tokens: Record<string, string> = { "--up": " #2ea ", "--down": "#e55" };
    const palette = readPalette({ getPropertyValue: (name) => tokens[name] ?? "" });
    expect(palette).toMatchObject({ up: "#2ea", down: "#e55", text: "#888888" });
  });
});
