import { describe, expect, it } from "vitest";

import { CALIBRATION_GAPS } from "../../../contract/index.ts";
import { fmtDateTime, fmtTime } from "../../../lib/format.ts";
import { blockFixture } from "../../../test/fixtures.ts";
import {
  bandAmountText,
  bandDistancePct,
  bandsBySide,
  calibrationText,
  calibrationTimeText,
  leverageText,
  mmrText,
  sweptActualText,
  sweptModelText,
  sweptSpanText,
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
      detail:
        "已积累 3.4 / 30 天实际强平数据，其中大波动日 1 / 5 天；没通过：天数不够、大波动日不够；校准达标之前只给相对强度，不给金额",
      calibrated: false,
    });
    const stale = calibrationText({ ...liq.calibration, status: "stale" });
    expect(stale.label).toBe("模型估算 · 校准已失效");
    expect(stale.detail).toMatch(/按未校准对待.*已积累 3\.4 \/ 30 天.*没通过/);
    expect(stale.calibrated).toBe(false);
  });

  it("旧快照没有进度：沿用只写天数的说法", () => {
    const old = { ...liq.calibration, progress: null };
    expect(calibrationText(old).detail).toBe("已积累 3 天实际强平数据；校准达标之前只给相对强度，不给金额");
    expect(calibrationText({ ...old, days: null }).detail).toMatch(/^还没有实际强平数据/);
    expect(calibrationText({ ...old, status: "stale" }).detail).not.toContain("已积累");
  });

  it.each([
    [0, "已积累 0 / 30 天"],
    [1.45, "已积累 1.4 / 30 天"],
    [29.99, "已积累 29.9 / 30 天"],
    [30, "已积累 30 / 30 天"],
  ])("天数向下取一位：%s", (days, text) => {
    const progress = { ...liq.calibration.progress!, days };
    expect(calibrationText({ ...liq.calibration, progress }).detail).toContain(text);
  });

  it("每种没通过的原因都有说法；没有已知的障碍时不写「没通过」", () => {
    const withGaps = (gaps: readonly (typeof CALIBRATION_GAPS)[number][]) =>
      calibrationText({ ...liq.calibration, progress: { ...liq.calibration.progress!, blocked_by: [...gaps] } }).detail;
    expect(withGaps(CALIBRATION_GAPS)).toContain(
      "没通过：天数不够、大波动日不够、样本外命中提升没达标、样本外相关系数没达标、没有合格的参数、拟合场所没有实际强平数据",
    );
    expect(withGaps([])).not.toContain("没通过");
  });

  it("横幅末尾的时刻：没校准过写上次尝试，达标过的写上次校准", () => {
    const { progress } = liq.calibration;
    expect(calibrationTimeText(liq.calibration)).toBe(`（上次尝试 ${fmtDateTime(progress!.last_try_ms)}）`);
    const done = { ...liq.calibration, status: "calibrated" as const, as_of_ms: 1_797_500_000_000 };
    expect(calibrationTimeText(done)).toBe(`（上次校准 ${fmtDateTime(1_797_500_000_000)}）`);
    expect(calibrationTimeText({ ...liq.calibration, progress: null })).toBe("");
    expect(calibrationTimeText({ ...liq.calibration, progress: { ...progress!, last_try_ms: null } })).toBe("");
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

  it("跨了几个 5 分钟才扫完的，另写扫到几点与整段价位", () => {
    const wide = { ...row, end_ms: row.ts_ms + 10 * 60_000, px_lo: 97_100, px_hi: 97_300 };
    expect(sweptSpanText(wide)).toEqual({ until: `扫到 ${fmtTime(wide.end_ms)}`, range: "97,100 – 97,300" });
    expect(sweptSpanText({ ...wide, px_lo: null, px_hi: null })?.range).toBeNull();
  });

  it("一个桶扫完的、旧快照没有结束时刻的，都不另写", () => {
    expect(sweptSpanText({ ...row, end_ms: row.ts_ms })).toBeNull();
    expect(sweptSpanText({ ...row, end_ms: null, px_lo: null, px_hi: null })).toBeNull();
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
