import { describe, expect, it } from "vitest";

import { flowSegments } from "./oiFlow.ts";
import { venueName } from "./venues.ts";

describe("flowSegments", () => {
  it("五项按固定顺序首尾相接，占比合计 100", () => {
    const segments = flowSegments({ open_long: 50, close_short: 10, open_short: 20, close_long: 15, unknown: 5 });
    expect(segments.map((s) => [s.key, s.x, s.sharePct])).toEqual([
      ["open_long", 0, 50],
      ["close_short", 50, 10],
      ["open_short", 60, 20],
      ["close_long", 80, 15],
      ["unknown", 95, 5],
    ]);
  });

  it("合计为 0 时不画", () => {
    expect(flowSegments({ open_long: 0, close_short: 0, open_short: 0, close_long: 0, unknown: 0 })).toEqual([]);
  });
});

describe("venueName", () => {
  it("认识的场所给中文名，不认识的原样返回", () => {
    expect(venueName("binance_coinm")).toBe("币安币本位");
    expect(venueName("kraken")).toBe("kraken");
  });
});
