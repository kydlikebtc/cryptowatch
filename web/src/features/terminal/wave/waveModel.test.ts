import { describe, expect, it } from "vitest";

import type { Booster } from "../../../contract/index.ts";
import { blockFixture } from "../../../test/fixtures.ts";
import { boosterValue, historyLatestFirst, phaseDurationText, phaseLamps, waveLevels } from "./waveModel.ts";

const { wave } = blockFixture("range").payload;

describe("phaseLamps · 六盏阶段灯", () => {
  it("只点亮当前阶段，当前阶段的名字用块里给的", () => {
    const lamps = phaseLamps({ ...wave.wave, phase_label: "箱体成熟（服务端）" });
    expect(lamps.map((lamp) => [lamp.no, lamp.label, lamp.current])).toEqual([
      [1, "箱体形成中", false],
      [2, "箱体成熟（服务端）", true],
      [3, "破位确认", false],
      [4, "流畅延伸", false],
      [5, "目标达成 / 窗口结束", false],
      [6, "破位失败", false],
    ]);
  });

  it("等待新箱体（null 阶段）时一盏都不亮", () => {
    const lamps = phaseLamps({ dir: 0, phase: null, phase_code: null, phase_label: "等待新箱体", tip: "" });
    expect(lamps.some((lamp) => lamp.current)).toBe(false);
    expect(lamps).toHaveLength(6);
  });
});

describe("phaseDurationText", () => {
  it("对比同阶段历史中位数；没有样本 / null 阶段时如实说明", () => {
    expect(phaseDurationText(wave.phase_duration)).toBe("本阶段已 10 小时 · 同阶段历史中位 26 小时（6 段）");
    expect(phaseDurationText({ cur_h: 3, median_h: null, n: 0 })).toBe("本阶段已 3 小时 · 同阶段还没有历史样本");
    expect(phaseDurationText({ cur_h: null, median_h: 26, n: 6 })).toBeNull();
  });
});

describe("waveLevels · 波段依据的五个价位", () => {
  it("自上而下，带距现价", () => {
    const levels = waveLevels(wave.range!, 97_200);
    expect(levels.map((l) => [l.label, l.price])).toEqual([
      ["上破确认位", 99_300],
      ["上沿", 98_600],
      ["中轴", 97_200],
      ["下沿", 95_800],
      ["下破确认位", 95_100],
    ]);
    expect(levels[2]!.distPct).toBe(0);
    expect(waveLevels(wave.range!, null).every((l) => l.distPct === null)).toBe(true);
  });
});

describe("boosterValue · 助推因子读数", () => {
  const byId = (id: Booster["id"]): Booster => wave.boosters.find((b) => b.id === id)!;

  it("按各因子口径写：z 值 / 分位 / 倍数", () => {
    expect(boosterValue(byId("F_zperp_24h"))).toBe("z +1.24");
    expect(boosterValue(byId("F_zperp_7d"))).toBe("z +0.61");
    expect(boosterValue(byId("F_spot_perp24"))).toBe("Δz −0.48");
    expect(boosterValue(byId("O_dvol_pct"))).toBe("38 分位");
    expect(boosterValue(byId("V_mkt24h"))).toBe("1.17 × 均值");
  });

  it("不可用的因子没有读数；纳指联动是两边 7 日涨幅的差，单位是百分点", () => {
    expect(boosterValue(byId("E_btc_qqq"))).toBe("—");
    expect(boosterValue({ ...byId("E_btc_qqq"), available: true, value: 3.24 })).toBe("+3.2 个百分点");
    expect(boosterValue({ ...byId("E_btc_qqq"), available: true, value: -0.42 })).toBe("−0.4 个百分点");
    // 标了可用却没有数值的坏数据：不编造。
    expect(boosterValue({ ...byId("V_mkt24h"), value: null })).toBe("—");
  });
});

describe("historyLatestFirst", () => {
  it("最近的一段排最前，不改动原数组", () => {
    const sorted = historyLatestFirst(wave.history);
    expect(sorted[0]).toBe(wave.history.at(-1));
    expect(sorted.at(-1)).toBe(wave.history[0]);
    expect(wave.history[0]!.start_ms).toBeLessThan(wave.history[1]!.start_ms);
  });
});
