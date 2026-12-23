import { describe, expect, it } from "vitest";

import type { SuspectModel, Suspected } from "../../contract/index.ts";
import { p4Fixture } from "../../test/fixtures.ts";
import {
  baseRates,
  combosText,
  compareText,
  featureText,
  featureValue,
  historyText,
  overview,
  scoreView,
} from "./suspectModel.ts";

const suspected = p4Fixture("pivots").payload.suspected;
const [M1, M2, M3] = suspected.models as [SuspectModel, SuspectModel, SuspectModel];
const idle: Suspected = {
  ...suspected,
  fired_high: 0,
  models: suspected.models.map((m) => ({ ...m, kind: null, score: 0, fired: false })),
};

describe("总览", () => {
  it("写触发了几个、哪个方向，不合成概率", () => {
    expect(overview(suspected)).toEqual({ fired: 1, total: 4, kind: "high", text: "1 / 4 个模型触发", side: "疑似见顶" });
    const low = { ...suspected, models: suspected.models.map((m) => ({ ...m, kind: "low" as const })) };
    expect(overview(low).side).toBe("疑似见底");
  });

  it("创了新高但没有模型触发：只说在看哪一侧，不写「疑似见顶」", () => {
    const none = { ...suspected, models: suspected.models.map((m) => ({ ...m, fired: false })) };
    expect(overview(none)).toMatchObject({ fired: 0, text: "0 / 4 个模型触发", side: "创了阶段新高，正在看是否见顶" });
  });

  it("门槛不成立：说明为什么没有得分", () => {
    expect(overview(idle)).toMatchObject({ fired: 0, kind: null, text: "未评估", side: "这根 4H K 线没有创阶段新高或新低，模型不评估" });
  });
});

/** 把前 n 个条件变成「数据不可用」。 */
function lose(model: SuspectModel, n: number): SuspectModel {
  const features = model.features.map((f, i) => (i < n ? { ...f, hit: null, value: null } : f));
  return { ...model, features, score: 0, fired: false };
}

describe("得分", () => {
  it("评估过：得分与阈值", () => {
    expect(scoreView(M1)).toEqual({ score: "100", threshold: "100", note: null });
  });

  it("没有创新高 / 新低：是没评估，不是 0 分", () => {
    expect(scoreView(idle.models[0]!)).toEqual({ score: "未评估", threshold: "100", note: null });
  });

  it("条件全都没有数据：写数据不可用，不写 0 分", () => {
    expect(scoreView(lose(M1, M1.features.length))).toEqual({ score: "数据不可用", threshold: "100", note: null });
  });

  it("部分条件没有数据：照给得分，但说明它偏低", () => {
    expect(scoreView({ ...lose(M1, 2), score: 40 })).toEqual({
      score: "40",
      threshold: "100",
      note: "2 个条件无数据，按 0 分计，得分偏低",
    });
  });

  it("总览里说清有几个模型根本没有数据可看", () => {
    const [first, ...others] = suspected.models;
    const models = [lose(first!, 9), ...others.map((m) => ({ ...m, fired: false }))];
    expect(overview({ ...suspected, models })).toMatchObject({
      text: "0 / 4 个模型触发",
      side: "创了阶段新高，正在看是否见顶；1 个模型没有数据，没有参与判断",
    });
  });
});

describe("历史精度", () => {
  it("样本充足：精度、区间、n 同时出现，取整到 1%", () => {
    expect(historyText(M1)).toBe("历史精度 28%（区间 20–37）· n=111");
  });

  it("30–99 次标低置信", () => {
    expect(historyText(M2)).toBe("历史精度 24%（区间 14–39）· n=45 · 低置信");
  });

  it("不足 30 次只给样本数，不给精度", () => {
    expect(historyText(M3)).toBe("历史 n=18 · 样本不足，不给精度");
    expect(historyText({ ...M3, n: 0 })).toBe("历史 n=0 · 样本不足，不给精度");
  });

  it("对照样本行基准率；缺一项就不写提升倍数", () => {
    expect(compareText(M1, suspected.base_rate_rows_pct)).toBe("对照基准率 16% · 提升 1.72 倍");
    expect(compareText({ ...M1, lift: null }, null)).toBe("基准率积累中");
    expect(compareText(M3, 16.2)).toBe("对照基准率 16%");
  });

  it("精度低于基准率时直说，不只给一个倍数", () => {
    expect(compareText({ ...M1, lift: 0.83 }, 36.5)).toBe("对照基准率 37% · 提升 0.83 倍（不如基准）");
  });
});

describe("基准率", () => {
  it("两个都给，并写清分母与方向", () => {
    expect(baseRates(suspected)).toEqual([
      { label: "全部 4H K 线里的见顶占比", text: "5%" },
      { label: "已创新高的 K 线里的见顶占比", text: "16%" },
    ]);
    const low = { ...suspected, models: suspected.models.map((m) => ({ ...m, kind: "low" as const })) };
    expect(baseRates(low).map((rate) => rate.label)).toEqual([
      "全部 4H K 线里的见底占比",
      "已创新低的 K 线里的见底占比",
    ]);
  });

  it("没有当前方向时两侧合并；分母不足显示积累中，不写 0", () => {
    expect(baseRates({ ...idle, base_rate_all_pct: null, base_rate_rows_pct: null })).toEqual([
      { label: "全部 4H K 线（见顶、见底各算一次的平均占比）", text: "积累中" },
      { label: "已创新高或新低的 K 线（各看自己方向的占比）", text: "积累中" },
    ]);
  });
});

describe("条件", () => {
  it.each([
    ["X2", 2.41, "2.41 倍"],
    ["X3", 1.87, "1.87 倍"],
    ["X4", 218.4, "+218.4 BTC"],
    ["X4", -35, "−35.0 BTC"],
    ["X5", -1, "看跌背离"],
    ["X5", 1, "看涨背离"],
    ["X5", 0, "没有背离"],
    ["X6", 0.42, "z +0.42"],
    ["X7", 61, "分位 61"],
    ["X8", 90.4, "分位 90"],
    ["X9", -2.1, "z −2.10"],
    ["X10", 0.1, "0.10 × ATR"],
    ["X11", 0, "z 0.00"],
    ["X12", 3.2, "3.20 倍"],
    ["X99", 1.5, "1.50"],
  ])("%s 的读数 %s 写成 %s", (id, value, text) => {
    expect(featureValue({ id, label: "任意", hit: true, value })).toBe(text);
  });

  it("命中 / 未命中 / 数据不可用 / 未评估是四种说法", () => {
    const [hit, , miss] = M1.features;
    expect(featureText(hit!, "high")).toEqual({ state: "hit", mark: "✓", text: "放量 2.41 倍", status: "成立" });
    expect(featureText(miss!, "high")).toMatchObject({ state: "miss", text: "主动量反向 +218.4 BTC", status: "不成立" });
    const lost = M3.features[1]!;
    expect(featureText(lost, "high")).toEqual({ state: "na", mark: "?", text: "强平放量", status: "数据不可用" });
    expect(featureText(lost, null).status).toBe("未评估");
  });
});

describe("组合库摘要", () => {
  it("激活数、已决行数、重估时间", () => {
    const text = combosText(suspected.combos!);
    expect(text[0]).toBe("已激活 2 / 240 个组合");
    expect(text[1]).toBe("样本行已决 797 / 812");
    expect(text[2]).toMatch(/^重估于 \d{2}-\d{2} \d{2}:\d{2}，下次 \d{2}-\d{2} \d{2}:\d{2}$/);
  });

  it("从未重估", () => {
    const combos = { ...suspected.combos!, active: 0, reestimated_ms: null, next_ms: null };
    expect(combosText(combos)[2]).toBe("还没有重估过");
  });
});
