import { describe, expect, it } from "vitest";

import { readPerfEnv } from "./env.ts";
import { frameDurations, frameStats } from "./frameStats.ts";

describe("帧统计", () => {
  it("时间戳换算成逐帧耗时", () => {
    expect(frameDurations([100, 116, 150])).toEqual([16, 34]);
    expect(frameDurations([100])).toEqual([]);
  });

  it("分位、最大值与超限帧数", () => {
    const durations = [...Array.from({ length: 99 }, () => 16), 300];
    expect(frameStats(durations, 33)).toEqual({ count: 100, p50: 16, p95: 16, max: 300, over: 1 });
  });

  it("一帧都没有时报错，不当成达标", () => {
    expect(() => frameStats([], 33)).toThrow("没有采到任何一帧");
  });
});

describe("测量参数", () => {
  it("有默认值，可用环境变量覆盖", () => {
    expect(readPerfEnv({})).toMatchObject({ port: 19_072, channel: undefined });
    expect(readPerfEnv({ PANO_PERF_PORT: "19073", PANO_PERF_DIR: "/tmp/x", E2E_BROWSER_CHANNEL: "chrome" })).toEqual({
      port: 19_073,
      workDir: "/tmp/x",
      channel: "chrome",
    });
  });

  it.each(["abc", "0", "70000", "1.5"])("端口 %s 不合法时报错", (value) => {
    expect(() => readPerfEnv({ PANO_PERF_PORT: value })).toThrow("不是合法端口");
  });
});
