import { describe, expect, it } from "vitest";

import {
  ACCUMULATING,
  distPct,
  fmtBtc,
  fmtExpiry,
  fmtHours,
  fmtLevel,
  fmtMacroValue,
  fmtSigned,
  fmtUsdMSigned,
  fmtUsdSigned,
  orAccumulating,
} from "./formatMarket.ts";

describe("fmtLevel", () => {
  it("价位：整数不带小数，非整数保留一位；空值与非正数显示占位符", () => {
    expect(fmtLevel(97_000)).toBe("97,000");
    expect(fmtLevel(97_412.5)).toBe("97,412.5");
    expect(fmtLevel(103_485.54)).toBe("103,485.5");
    expect(fmtLevel(null)).toBe("—");
    expect(fmtLevel(0)).toBe("—");
    expect(fmtLevel(Number.NaN)).toBe("—");
  });
});

describe("fmtBtc", () => {
  it("按量级缩写", () => {
    expect(fmtBtc(2_914_880.6)).toBe("2.91M");
    expect(fmtBtc(212_190)).toBe("212.2K");
    expect(fmtBtc(7_950)).toBe("7,950");
    expect(fmtBtc(412.6)).toBe("413");
    expect(fmtBtc(96.4)).toBe("96.4");
    expect(fmtBtc(0)).toBe("0.0");
    expect(fmtBtc(null)).toBe("—");
  });

  it("带符号：正数加号，负数用真正的减号", () => {
    expect(fmtBtc(1_426.5, { signed: true })).toBe("+1,427");
    expect(fmtBtc(-640, { signed: true })).toBe("−640");
    expect(fmtBtc(-85_000, { signed: true })).toBe("−85.0K");
    expect(fmtBtc(0, { signed: true })).toBe("0.0");
    expect(fmtBtc(-640)).toBe("−640");
  });
});

describe("fmtSigned", () => {
  it("带符号的小数；零不带符号", () => {
    expect(fmtSigned(0.0012, 4)).toBe("+0.0012");
    expect(fmtSigned(-2.5042, 2)).toBe("−2.50");
    expect(fmtSigned(0, 2)).toBe("0.00");
    expect(fmtSigned(-0.00001, 2)).toBe("0.00");
    expect(fmtSigned(null, 2)).toBe("—");
  });
});

describe("fmtUsdMSigned", () => {
  it("百万美元带符号，负数不会被当成「小于一百万」", () => {
    expect(fmtUsdMSigned(33)).toBe("+$33.0M");
    expect(fmtUsdMSigned(-4.2)).toBe("−$4.2M");
    expect(fmtUsdMSigned(-1_240)).toBe("−$1.24B");
    expect(fmtUsdMSigned(0.4)).toBe("+$400K");
    expect(fmtUsdMSigned(0)).toBe("$0");
    expect(fmtUsdMSigned(null)).toBe("—");
  });
});

describe("fmtUsdSigned", () => {
  it("美元差值带符号", () => {
    expect(fmtUsdSigned(18.4)).toBe("+$18.4");
    expect(fmtUsdSigned(-3)).toBe("−$3.0");
    expect(fmtUsdSigned(0)).toBe("$0.0");
    expect(fmtUsdSigned(null)).toBe("—");
  });
});

describe("fmtHours / fmtExpiry", () => {
  it("不足三天按小时，否则按天", () => {
    expect(fmtHours(22)).toBe("22 小时");
    expect(fmtHours(0.4)).toBe("不足 1 小时");
    expect(fmtHours(142)).toBe("5.9 天");
    expect(fmtHours(null)).toBe("—");
  });

  it("交割日只留月-日；认不出的原样返回", () => {
    expect(fmtExpiry("2026-12-25")).toBe("12-25");
    expect(fmtExpiry("soon")).toBe("soon");
    expect(fmtExpiry(null)).toBe("—");
  });
});

describe("fmtMacroValue", () => {
  it("认识的单位换成习惯写法，不认识的把单位跟在后面", () => {
    expect(fmtMacroValue(312.48, "usd_bn")).toBe("$312.48B");
    expect(fmtMacroValue(42, "usd_m")).toBe("$42.0M");
    expect(fmtMacroValue(4.25, "pct")).toBe("4.25%");
    expect(fmtMacroValue(18_250.5, "pts")).toBe("18,250.50 pts");
    expect(fmtMacroValue(7, null)).toBe("7.00");
    expect(fmtMacroValue(null, "usd_bn")).toBe("—");
  });
});

describe("distPct / orAccumulating", () => {
  it("目标价相对现价的百分比", () => {
    expect(distPct(101_000, 100_000)).toBeCloseTo(1, 9);
    expect(distPct(99_000, 100_000)).toBeCloseTo(-1, 9);
    expect(distPct(null, 100_000)).toBeNull();
    expect(distPct(1, null)).toBeNull();
    expect(distPct(1, 0)).toBeNull();
  });

  it("需要积累历史的字段：空值显示「积累中」而不是 0", () => {
    expect(orAccumulating(null, () => "x")).toBe(ACCUMULATING);
    expect(orAccumulating(0, (v) => v.toFixed(1))).toBe("0.0");
  });
});
