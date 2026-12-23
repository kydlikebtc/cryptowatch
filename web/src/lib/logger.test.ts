import { describe, expect, it } from "vitest";

import type { LogEntry } from "./logger.ts";
import { createLogger, getRecentLogs, setLogLevel, setLogSink } from "./logger.ts";

describe("logger", () => {
  it("输出结构化条目并带上上下文", () => {
    const seen: LogEntry[] = [];
    setLogSink((entry) => seen.push(entry));
    setLogLevel("debug");
    createLogger("data.blocks").info("block.fetched", { name: "squeeze", status: 200 });
    expect(seen).toHaveLength(1);
    expect(seen[0]).toMatchObject({
      level: "info",
      logger: "data.blocks",
      event: "block.fetched",
      ctx: { name: "squeeze", status: 200 },
    });
    expect(typeof seen[0]!.ts).toBe("string");
  });

  it("低于当前级别的不输出", () => {
    const seen: LogEntry[] = [];
    setLogSink((entry) => seen.push(entry));
    setLogLevel("warn");
    const log = createLogger("x");
    log.debug("a");
    log.info("b");
    log.warn("c");
    log.error("d", { error: new Error("boom") });
    expect(seen.map((e) => e.event)).toEqual(["c", "d"]);
    expect(seen[1]!.ctx).toEqual({ error: "Error: boom" });
  });

  it("保留最近的日志供排查，且有上限", () => {
    setLogLevel("debug");
    const log = createLogger("ring");
    for (let i = 0; i < 250; i += 1) log.debug("tick", { i });
    const recent = getRecentLogs();
    expect(recent.length).toBe(200);
    expect(recent.at(-1)!.ctx).toEqual({ i: 249 });
  });

  it("sink 抛错不影响业务", () => {
    setLogSink(() => {
      throw new Error("sink down");
    });
    setLogLevel("debug");
    expect(() => {
      createLogger("x").error("still.ok");
    }).not.toThrow();
  });
});
