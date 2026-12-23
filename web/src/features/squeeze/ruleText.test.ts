import { describe, expect, it } from "vitest";

import { squeezeFixture } from "../../test/fixtures.ts";
import { describeFactors, describePrefilter, describeSignals } from "./ruleText.ts";

const rules = squeezeFixture().payload.rules;

describe("describeFactors", () => {
  const factors = describeFactors(rules.factors);

  it("六个因子按 f1..f6 顺序输出，带满分", () => {
    expect(factors.map((f) => f.key)).toEqual(["f1", "f2", "f3", "f4", "f5", "f6"]);
    expect(factors.map((f) => f.label)).toEqual([
      "盘面结构",
      "中小盘换手",
      "OI 暴增",
      "费率与基差",
      "筹码背离",
      "基因与洗盘",
    ]);
    expect(factors.map((f) => f.maxScore)).toEqual([34, 10, 26, 18, 12, 16]);
  });

  it("条件文案完全由规则数据生成", () => {
    expect(factors[0]!.lines).toEqual(["无现货 +20", "费率 1h 一结 +14", "费率 4h 一结 +12"]);
    expect(factors[1]!.note).toBe("仅 OI ≤ $36.0M 的标的计分");
    expect(factors[1]!.lines).toEqual(["OI ÷ 24h 成交额 < 0.2 +10", "OI ÷ 24h 成交额 < 0.4 +6"]);
    expect(factors[2]!.lines[0]).toBe("≥ 80% +26");
    expect(factors[3]!.lines).toEqual([
      "费率 ≤ −0.05% +14",
      "费率 ≤ −0.01% +8",
      "费率 ≤ −0.005% +6",
      "基差 ≤ −0.35% 再 +4",
    ]);
    expect(factors[4]!.lines.at(-1)).toBe("全体多空比 < 0.95 再 +4");
    expect(factors[5]!.lines.at(-1)).toBe("7 日回撤在 −45% ~ −10% 之间 再 +6");
  });
});

describe("describePrefilter / describeSignals", () => {
  it("粗筛条件", () => {
    expect(describePrefilter(rules.prefilter)).toEqual([
      "24h 成交额 ≥ $5.0M",
      "且满足任一：24h 涨跌幅绝对值 ≥ 8%",
      "资金费率 ≤ −0.005%",
      "无现货",
      "成交额排名前 150",
      "每所深扫上限 150 个",
    ]);
  });

  it("关闭「无现货」入围条件时不输出该行", () => {
    const lines = describePrefilter({ ...rules.prefilter, include_no_spot: false });
    expect(lines).not.toContain("无现货");
  });

  it("信号与归因参数", () => {
    expect(describeSignals(rules.signals)).toEqual([
      "同一标的同一阶段 6 小时内不重复记录",
      "归因窗口：+4h / +24h / +48h / +72h",
      "窗口结束 15 分钟后才回填，只用已收盘的 15 分钟 K 线",
      "K 线覆盖率低于 90% 不回填",
      "阶段统计取近 7 日；最多展示最近 200 条信号",
    ]);
  });
});
