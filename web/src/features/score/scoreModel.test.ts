import { describe, expect, it } from "vitest";

import type { FactorRow, ScorePoint, ScoreView } from "../../contract/index.ts";
import { blockFixture } from "../../test/fixtures.ts";
import {
  STEP_MS,
  baselineText,
  categoryText,
  historyChart,
  normText,
  pointsText,
  rawText,
  scoreText,
  spanOf,
  splitFactors,
  statusText,
} from "./scoreModel.ts";

const block = blockFixture("score").payload;
const prior = block.live;
const trained = { from_ms: Date.UTC(2023, 0, 1), to_ms: Date.UTC(2026, 5, 30), run_id: "fit-x" };
const base = block.factors.find((row) => row.id === "F_zspot_24h")!;

function row(patch: Partial<FactorRow>): FactorRow {
  return { ...base, ...patch };
}

describe("分数与状态文案", () => {
  it("分数带符号；null 是「数据不足」，绝不是 0", () => {
    expect(scoreText(46)).toBe("+46");
    expect(scoreText(-7)).toBe("−7");
    expect(scoreText(0)).toBe("0");
    expect(scoreText(null)).toBe("数据不足");
  });

  it("先验等权版写明长历史检验的结论；没有结论写未知", () => {
    expect(statusText(prior, block.disclosure)).toBe("实验评分 · 先验等权 · 长历史检验不显著");
    expect(statusText({ ...prior, evidence: null }, block.disclosure)).toBe("实验评分 · 先验等权 · 长历史检验未知");
  });

  it("回测定权版写出训练区间与留出集结果", () => {
    const view: ScoreView = { ...prior, status: "calibrated", trained };
    const ic = { window_h: 24, value: 0.041, t_adj: 2.1, n_eff: 60 };
    expect(statusText(view, { ...block.disclosure, holdout_checked: true, ic })).toBe(
      "回测定权 · 训练区间 2023-01-01 至 2026-06-30 · 留出集 IC +0.041（N_eff 60）",
    );
  });

  it("定过权但没核对留出集：仍是实验评分，并写明没核对", () => {
    const view: ScoreView = { ...prior, trained };
    expect(statusText(view, block.disclosure)).toBe(
      "实验评分 · 训练区间 2023-01-01 至 2026-06-30 · 留出集未核对",
    );
  });

  it("影子版本没有随块下发留出集数字：不编，也不说没核对", () => {
    expect(statusText({ ...prior, status: "calibrated", trained }, null)).toBe(
      "回测定权 · 训练区间 2023-01-01 至 2026-06-30",
    );
  });
});

describe("因子表的一格", () => {
  it.each([
    [{ raw_unit: "z", raw: 2.084 }, "2.08"],
    [{ raw_unit: "z", raw: -0.5 }, "−0.50"],
    [{ raw_unit: "btc", raw: 412.6 }, "413 BTC"],
    [{ raw_unit: "share", raw: 0.5231 }, "52.3%"],
    [{ raw_unit: "pct", raw: 0.0141 }, "0.014%"],
    [{ raw_unit: "pct", raw: -4.217 }, "−4.22%"],
    [{ raw_unit: "pp", raw: 0.0052 }, "0.005 百分点"],
    [{ raw_unit: "x", raw: 1.316 }, "1.32×"],
    [{ raw_unit: "ratio", raw: 1.316 }, "1.32"],
    [{ raw_unit: "pctile", raw: 62.4 }, "62%"],
    [{ raw_unit: "atr", raw: -1.25 }, "−1.25 ATR"],
    [{ raw_unit: "points", raw: 3.4 }, "3.40 点"],
    [{ raw_unit: "sign", raw: 0.031 }, "0.03"],
    [{ raw_unit: "furlong", raw: 2 }, "2.00 furlong"],
    [{ raw_unit: "z", raw: null }, "—"],
  ] as const)("原始值带单位 %j → %s", (patch, text) => {
    expect(rawText(row(patch))).toBe(text);
  });

  it("类别因子显示中文类别，不认识的原样显示", () => {
    expect(rawText(row({ id: "S_va_pos", raw: null, norm: null, cat: "above" }))).toBe("价值区上方");
    expect(categoryText("P_oi_px_quadrant", "close_short")).toBe("空头平仓");
    // 不判断多半是价格与主动买卖反向，不是变化太小。
    expect(categoryText("P_oi_px_quadrant", "unknown")).toBe("价格与主动买卖不同向，不判断");
    expect(categoryText("S_wave_phase", "none")).toBe("无阶段");
    expect(categoryText("S_breakout_state", "up.hot.golden.active")).toBe("向上破位 · 明显放量 · 黄金窗口内");
    expect(categoryText("S_breakout_state", "down.na.normal.failed")).toBe("向下破位 · 量能未知 · 已失败");
    expect(categoryText("S_breakout_state", "none")).toBe("无破位");
    expect(categoryText("S_breakout_state", "sideways.x")).toBe("sideways.x");
    expect(categoryText("E_event_window", "pre_24h")).toBe("事件前 24 小时");
    expect(categoryText("Z_new", "weird")).toBe("weird");
  });

  it.each([
    ["short_baseline", "积累中"],
    ["not_connected", "暂无读数（未接入，或刚换规则版本）"],
    ["no_data", "无数据"],
    ["low_coverage", "覆盖不足"],
    ["stale_input", "输入过期"],
    ["zero_dispersion", "离散度为 0"],
    ["disabled", "未启用"],
  ] as const)("缺标准化值时写原因 %s → %s，不写 0", (reason, text) => {
    expect(normText(row({ norm: null, reason }))).toBe(text);
  });

  it.each(["S_range_pos_4h", "S_box_age_rel"])("%s 没有读数：多半是当前没有箱体，不写成输入过期", (id) => {
    for (const reason of ["stale_input", "no_data"] as const) {
      expect(normText(row({ id, norm: null, reason }))).toBe("当前没有箱体，或没有新读数");
    }
    expect(normText(row({ id, norm: null, reason: "short_baseline" }))).toBe("积累中");
    expect(normText(row({ id, norm: 0.5, reason: null }))).toBe("0.50");
  });

  it("有标准化值就显示；类别因子没有这个概念", () => {
    expect(normText(row({ norm: -0.18 }))).toBe("−0.18");
    expect(normText(row({ norm: 0 }))).toBe("0.00");
    expect(normText(row({ raw: null, norm: null, cat: "above" }))).toBe("按类别");
  });

  it("得分写成「得分 / 权重」；缺数据与许可未清各有说法", () => {
    expect(pointsText(row({ points: 10, weight: 10 }))).toBe("+10 / 10");
    expect(pointsText(row({ points: -1.5, weight: 3 }))).toBe("−1.5 / 3");
    expect(pointsText(row({ points: 0, weight: 10 }))).toBe("0 / 10");
    expect(pointsText(row({ points: null, norm: null, reason: "no_data" }))).toBe("缺数据，不计");
    expect(pointsText(row({ points: null, norm: 0.4, reason: null }))).toBe("许可未确认，不计");
    expect(pointsText(row({ points: null, weight: 0, layer: "watch" }))).toBe("只观察");
  });

  it("基线样本数带上回灌占比；不用基线的写「不需要」", () => {
    expect(baselineText(row({ baseline_n: 180, seed_share: 0 }))).toBe("180");
    expect(baselineText(row({ baseline_n: 2190, seed_share: 0.834 }))).toBe("2,190（回灌 83%）");
    expect(baselineText(row({ baseline_n: 0, reason: null }))).toBe("不需要");
    expect(baselineText(row({ baseline_n: 0, reason: "short_baseline", norm: null }))).toBe("0");
    expect(baselineText(row({ baseline_n: 0, reason: "no_data", norm: null, raw: null }))).toBe("—");
  });

  it("计分与只观察的因子分开，各自保持原来的顺序", () => {
    const { scored, watch } = splitFactors(block.factors);
    expect(scored).toHaveLength(19);
    expect(scored.length + watch.length).toBe(block.factors.length);
    expect(watch.every((item) => item.weight === 0)).toBe(true);
    const order = block.factors.map((item) => item.id);
    expect(scored.map((item) => order.indexOf(item.id))).toEqual(
      scored.map((item) => order.indexOf(item.id)).sort((a, b) => a - b),
    );
  });
});

describe("近 30 日曲线", () => {
  const box = { width: 100, height: 40, padX: 0, padY: 0 };
  const at = (slot: number, score: number): ScorePoint => ({ ts_ms: slot * STEP_MS, score, band: "neutral" });

  it("按时间定位，纵轴固定 −100…100", () => {
    const chart = historyChart([at(0, 100), at(1, 0), at(2, -100)], box)!;
    expect(chart.lines).toEqual(["M0,0 L50,20 L100,40"]);
    expect(chart.zeroY).toBe(20);
    expect(chart.last).toEqual({ x: 100, y: 40 });
    expect(chart.dots).toEqual([]);
  });

  it("缺格处断开，不连过去；落单的点画成圆点", () => {
    const chart = historyChart([at(0, 0), at(1, 0), at(3, 50), at(5, 0), at(6, 0), at(10, 0)], box)!;
    expect(chart.lines).toEqual(["M0,20 L10,20", "M50,20 L60,20"]);
    expect(chart.dots).toEqual([
      { x: 30, y: 10 },
      { x: 100, y: 20 },
    ]);
  });

  it("两条曲线共用一根横轴：各画各的一段，中间不相连", () => {
    const [past, live] = [[at(0, 0), at(1, 0)], [at(3, 0), at(4, 100)]];
    const axis = spanOf(live, past);
    expect(axis).toEqual({ fromMs: 0, toMs: 4 * STEP_MS });
    expect(historyChart(past, box, axis)?.lines).toEqual(["M0,20 L25,20"]);
    expect(historyChart(live, box, axis)?.lines).toEqual(["M75,20 L100,0"]);
    expect(spanOf([], live)).toEqual({ fromMs: 3 * STEP_MS, toMs: 4 * STEP_MS });
    expect(spanOf([], [])).toBeNull();
  });

  it("只有一个点画在右端；没有点返回 null", () => {
    expect(historyChart([at(4, 50)], box)).toMatchObject({ lines: [], dots: [{ x: 100, y: 10 }] });
    expect(historyChart([], box)).toBeNull();
  });
});
