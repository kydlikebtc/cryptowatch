import { describe, expect, it } from "vitest";

import { fmtBytes, fmtCadence, fmtRemaining } from "./format.ts";

describe("fmtBytes", () => {
  it.each([
    [null, "—"],
    [0, "0 B"],
    [1023, "1023 B"],
    [1536, "1.5 KB"],
    [5_242_880, "5.0 MB"],
    [3_221_225_472, "3.00 GB"],
  ])("%s → %s", (bytes, text) => {
    expect(fmtBytes(bytes)).toBe(text);
  });
});

describe("fmtCadence", () => {
  it.each([
    [60, "60 秒"],
    [300, "5 分钟"],
    [28_800, "8 小时"],
  ])("%s → %s", (seconds, text) => {
    expect(fmtCadence(seconds)).toBe(text);
  });
});

describe("fmtRemaining", () => {
  it.each([
    [0, "已到期"],
    [3_600_000, "不足 1 天"],
    [86_400_000 * 2.4, "还剩 2 天"],
    [86_400_000 * 30 - 1000, "还剩 30 天"],
  ])("%s → %s", (left, text) => {
    expect(fmtRemaining(1000 + left, 1000)).toBe(text);
  });
});
