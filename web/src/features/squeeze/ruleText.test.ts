import { describe, expect, it } from "vitest";

import { HIT_CODES, parseEnvelope } from "../../contract/index.ts";
import { rawLegacyFixture, squeezeFixture } from "../../test/fixtures.ts";
import { describeFactors, describeHits, describePairing, describePrefilter, describeSignals } from "./ruleText.ts";

const rules = squeezeFixture().payload.rules;
const legacyRules = parseEnvelope("squeeze", rawLegacyFixture("squeeze-1.0")).payload.rules;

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
    expect(factors[0]!.lines).toEqual(["本所无现货 +20", "费率 1h 一结 +14", "费率 4h 一结 +12"]);
    expect(factors[0]!.note).toBe("结算周期加分可与「本所无现货」叠加；没列出的结算周期不加分");
    expect(factors[2]!.note).toBe("24h 与 48h 的 OI 变化取较大者；按美元价值算，含价格涨跌");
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
      "本所无现货",
      "成交额排名前 150",
      "每所深扫上限 150 个",
    ]);
  });

  it("关闭「无现货」入围条件时不输出该行", () => {
    const lines = describePrefilter({ ...rules.prefilter, include_no_spot: false });
    expect(lines).not.toContain("本所无现货");
  });

  it("现行规则：只在进入阶段时记，写明中断容忍期与冷却期；统计周期取自规则", () => {
    expect(describeSignals(rules.signals)).toEqual([
      "只在标的进入非观察阶段时记一条，停留期间不重复记",
      "中断不超过 30 分钟仍算连续停留，不算重新进入",
      "距同一标的同一阶段的上一条不满 6 小时，再次进入也不记（压住来回抖动）",
      "归因窗口：+4h / +24h / +48h / +72h",
      "窗口结束 15 分钟后才回填，只用已收盘的 15 分钟 K 线",
      "K 线覆盖率低于 90% 不回填",
      "阶段表现统计近 7 日 / 近 90 日，只算当前规则版本；最多展示最近 200 条信号",
    ]);
  });

  it("没有容忍期或冷却期时不写那一句", () => {
    const lines = describeSignals({ ...rules.signals, stage_gap_min: 0, cooldown_h: 0 });
    expect(lines[0]).toBe("只在标的进入非观察阶段时记一条，停留期间不重复记");
    expect(lines[1]).toBe("归因窗口：+4h / +24h / +48h / +72h");
  });

  it("旧快照的规则：停留时过了冷却期会再记一条，统计只有一个周期", () => {
    expect(describeSignals(legacyRules.signals)).toEqual([
      "同一标的同一阶段 6 小时内不重复记录，停留更久会再记一条",
      "归因窗口：+4h / +24h / +48h / +72h",
      "窗口结束 15 分钟后才回填，只用已收盘的 15 分钟 K 线",
      "K 线覆盖率低于 90% 不回填",
      "阶段统计取近 7 日；最多展示最近 200 条信号",
    ]);
  });
});

describe("describePairing", () => {
  it("写出价差门槛；旧规则没有门槛，照实说只看代号", () => {
    expect(describePairing(rules.dual)).toBe("两所代号相同、按合约倍数换算后价差不超过 5% 才配对");
    expect(describePairing(legacyRules.dual)).toBe("两所代号相同就配对，不比较价格");
  });
});

describe("describeHits", () => {
  it("按因子分组列出全部命中条件，门槛取最宽的一档", () => {
    const groups = describeHits(rules.factors);
    expect(groups.map((group) => group.label)).toEqual(describeFactors(rules.factors).map((factor) => factor.label));
    expect(groups.flatMap((group) => group.hits.map((hit) => hit.code))).toEqual([...HIT_CODES]);
    expect(groups.flatMap((group) => group.hits.map((hit) => hit.text))).toEqual([
      "本所无现货",
      "费率 1h / 4h 一结",
      "OI ÷ 成交额 < 0.4",
      "OI 增幅 ≥ 10%",
      "费率 ≤ −0.005%",
      "基差 ≤ −0.35%",
      "大户 ÷ 全体 ≥ 1.3",
      "全体多空比 < 0.95",
      "3 日涨幅 ≥ 45%",
      "7 日回撤 −45% ~ −10%",
    ]);
  });
});
