import { describe, expect, it } from "vitest";

import { blockFixture } from "../../../test/fixtures.ts";
import {
  bandAmountText,
  bandDistancePct,
  bandsBySide,
  calibrationText,
  leverageText,
  mmrText,
  sweptActualText,
  sweptModelText,
  windowText,
} from "./liqEstModel.ts";

const liq = blockFixture("liq_est").payload;
const short = liq.profiles[0]!;
const SHORT_SIDE = short.bands[2]!; // 98,350 – 98,700 空头
const LONG_SIDE = short.bands[3]!; // 96,400 – 96,700 多头

describe("校准状态", () => {
  it("未校准 / 校准过期都不给金额，并说明原因", () => {
    expect(calibrationText(liq.calibration)).toEqual({
      label: "模型估算 · 未校准",
      detail: "已积累 3 天实际强平数据；校准达标之前只给相对强度，不给金额",
      calibrated: false,
    });
    expect(calibrationText({ ...liq.calibration, days: null }).detail).toMatch(/^还没有实际强平数据/);
    const stale = calibrationText({ ...liq.calibration, status: "stale" });
    expect(stale.label).toBe("模型估算 · 校准已失效");
    expect(stale.calibrated).toBe(false);
  });

  it("已校准：给出样本外的两项指标", () => {
    const done = calibrationText({
      status: "calibrated",
      as_of_ms: 1,
      lift: 1.82,
      spearman: 0.36,
      days: 37,
      progress: null,
    });
    expect(done).toEqual({
      label: "模型估算 · 已校准",
      detail: "用 37 天实际强平数据拟合；样本外命中提升 1.82 倍，相关系数 0.36",
      calibrated: true,
    });
  });
});

describe("估算带取数", () => {
  it("按侧拆开：空头在现价上方、多头在下方，各自仍是降序", () => {
    const { above, below } = bandsBySide(short.bands);
    expect(above.map((b) => b.px_lo)).toEqual([101_100, 99_150, 98_350]);
    expect(below.map((b) => b.px_lo)).toEqual([96_400, 95_150, 93_350]);
  });

  it("距现价按靠近现价的那一沿算", () => {
    expect(bandDistancePct(SHORT_SIDE, 97_412.5)).toBeCloseTo((98_350 / 97_412.5 - 1) * 100, 6);
    expect(bandDistancePct(LONG_SIDE, 97_412.5)).toBeCloseTo((96_700 / 97_412.5 - 1) * 100, 6);
    expect(bandDistancePct(LONG_SIDE, null)).toBeNull();
  });

  it("没校准时即使块里带了金额也不显示", () => {
    expect(bandAmountText({ ...LONG_SIDE, amount_m: 12.3 }, false)).toBeNull();
    expect(bandAmountText({ ...LONG_SIDE, amount_m: 12.3 }, true)).toBe("约 $12.3M");
    expect(bandAmountText(LONG_SIDE, true)).toBeNull();
  });
});

describe("已扫带的对照", () => {
  const row = liq.swept[0]!;
  it("实际额是下限时写「≥」；没有强平数据不写 0", () => {
    expect(sweptActualText(row)).toBe("≥ $3.6M");
    expect(sweptActualText({ ...row, actual_lower_bound: false })).toBe("$3.6M");
    expect(sweptActualText({ ...row, actual_usd_m: null })).toBe("无强平数据");
  });

  it("模型额未校准时写「未校准」", () => {
    expect(sweptModelText({ ...row, model_usd_m: 5 }, false)).toBe("未校准");
    expect(sweptModelText({ ...row, model_usd_m: 5 }, true)).toBe("约 $5.0M");
    expect(sweptModelText({ ...row, model_usd_m: null }, true)).toBe("—");
  });
});

describe("模型假设的写法", () => {
  it("窗口、杠杆、维持保证金率", () => {
    expect(windowText(72)).toBe("3 天");
    expect(windowText(720)).toBe("30 天");
    expect(windowText(36)).toBe("36 小时");
    expect(leverageText(short.leverage)).toBe("25× 30%、50× 35%、100× 35%");
    expect(mmrText(short.mmr)).toBe("币安 0.40%、Bybit 0.33%、OKX 0.40%");
  });
});
