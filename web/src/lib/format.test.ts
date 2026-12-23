import { describe, expect, it } from "vitest";

import {
  DASH,
  fmtAge,
  fmtDate,
  fmtDateTime,
  fmtDuration,
  fmtFunding,
  fmtInt,
  fmtPct,
  fmtPrice,
  fmtRatio,
  fmtTime,
  fmtUsdM,
  toneOf,
} from "./format.ts";

describe("fmtPrice", () => {
  it.each([
    [64123.456, "64,123.46"],
    [1234.5, "1,234.50"],
    [182.345, "182.35"],
    [3.14159, "3.1416"],
    [1, "1.0000"],
    [0.4821, "0.4821"],
    [0.07315, "0.07315"],
    [0.000012346, "0.00001235"],
  ])("%s → %s", (input, expected) => {
    expect(fmtPrice(input)).toBe(expected);
  });

  it("空值与非法值显示占位符", () => {
    expect(fmtPrice(null)).toBe(DASH);
    expect(fmtPrice(Number.NaN)).toBe(DASH);
    expect(fmtPrice(0)).toBe(DASH);
  });
});

describe("fmtPct", () => {
  it("默认带正负号、两位小数", () => {
    expect(fmtPct(1.5)).toBe("+1.50%");
    expect(fmtPct(-12.345)).toBe("−12.35%");
    expect(fmtPct(0)).toBe("0.00%");
  });

  it("可关闭正号、调整小数位", () => {
    expect(fmtPct(33.3, { signed: false, digits: 1 })).toBe("33.3%");
    expect(fmtPct(142, { digits: 0 })).toBe("+142%");
  });

  it("极小的负数不显示成 −0.00%", () => {
    expect(fmtPct(-0.001)).toBe("0.00%");
  });

  it("空值显示占位符", () => {
    expect(fmtPct(null)).toBe(DASH);
    expect(fmtPct(undefined)).toBe(DASH);
  });
});

describe("fmtFunding", () => {
  it("费率保留三位小数", () => {
    expect(fmtFunding(-0.182)).toBe("−0.182%");
    expect(fmtFunding(0.004)).toBe("+0.004%");
    expect(fmtFunding(null)).toBe(DASH);
  });
});

describe("fmtUsdM", () => {
  it.each([
    [412.5, "$412.5M"],
    [31.2, "$31.2M"],
    [1240, "$1.24B"],
    [0.85, "$850K"],
    [0, "$0"],
  ])("%s 百万美元 → %s", (input, expected) => {
    expect(fmtUsdM(input)).toBe(expected);
  });

  it("空值显示占位符", () => {
    expect(fmtUsdM(null)).toBe(DASH);
  });
});

describe("fmtRatio / fmtInt", () => {
  it("比值默认两位小数", () => {
    expect(fmtRatio(2.182)).toBe("2.18");
    expect(fmtRatio(0.0756, 3)).toBe("0.076");
    expect(fmtRatio(null)).toBe(DASH);
  });

  it("整数带千分位", () => {
    expect(fmtInt(12345)).toBe("12,345");
    expect(fmtInt(null)).toBe(DASH);
  });
});

describe("时间", () => {
  const ms = Date.UTC(2026, 11, 19, 9, 58, 22);

  it("按指定时区格式化", () => {
    expect(fmtTime(ms, "UTC")).toBe("09:58");
    expect(fmtDateTime(ms, "UTC")).toBe("12-19 09:58");
    expect(fmtDateTime(ms, "Asia/Shanghai")).toBe("12-19 17:58");
    expect(fmtDate(ms, "UTC")).toBe("2026-12-19");
    expect(fmtTime(null, "UTC")).toBe(DASH);
    expect(fmtDateTime(null, "UTC")).toBe(DASH);
    expect(fmtDate(null, "UTC")).toBe(DASH);
  });

  it("fmtAge 给出相对时间", () => {
    expect(fmtAge(5_000)).toBe("刚刚");
    expect(fmtAge(-3_000)).toBe("刚刚");
    expect(fmtAge(59_000)).toBe("59 秒前");
    expect(fmtAge(3 * 60_000)).toBe("3 分钟前");
    expect(fmtAge(2 * 3_600_000 + 60_000)).toBe("2 小时前");
    expect(fmtAge(3 * 86_400_000)).toBe("3 天前");
    expect(fmtAge(null)).toBe(DASH);
  });

  it("fmtDuration 给出耗时", () => {
    expect(fmtDuration(850)).toBe("850 毫秒");
    expect(fmtDuration(95_600)).toBe("95.6 秒");
    expect(fmtDuration(125_000)).toBe("2 分 5 秒");
    expect(fmtDuration(null)).toBe(DASH);
  });
});

describe("toneOf", () => {
  it("按正负给出状态色", () => {
    expect(toneOf(1)).toBe("up");
    expect(toneOf(-1)).toBe("down");
    expect(toneOf(0)).toBe("flat");
    expect(toneOf(null)).toBe("na");
  });
});
