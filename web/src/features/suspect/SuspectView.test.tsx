import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import type { Suspected } from "../../contract/index.ts";
import { p4Fixture } from "../../test/fixtures.ts";
import { SuspectView } from "./SuspectView.tsx";

const suspected = p4Fixture("pivots").payload.suspected;

function show(patch: Partial<Suspected> = {}): HTMLElement {
  render(<SuspectView suspected={{ ...suspected, ...patch }} />);
  return screen.getByTestId("pivot-suspected");
}

function models(root: HTMLElement): HTMLElement[] {
  return within(within(root).getByRole("list", { name: "疑似拐点模型" })).getAllByTestId("suspect-model");
}

describe("疑似拐点 · 四模型视图", () => {
  it("总览、依据的 K 线与两个基准率", () => {
    const root = show();
    expect(root).toHaveTextContent("疑似拐点（提前预警）");
    expect(root).toHaveTextContent("1 / 4 个模型触发");
    expect(root).toHaveTextContent("疑似见顶");
    expect(root).toHaveTextContent(/依据 \d{2}-\d{2} \d{2}:\d{2} 收盘的 4H K 线/);
    expect(root).toHaveTextContent("基准率 全部 4H K 线里的见顶占比 5% · 已创新高的 K 线里的见顶占比 16%");
  });

  it("四张模型卡：得分、阈值、条件、精度口径同屏", () => {
    const [m1, m2, m3, m4] = models(show());
    expect(m1).toHaveTextContent("M1量价衰竭触发");
    expect(m1).toHaveTextContent("得分 100 / 阈值 100");
    expect(m1).toHaveTextContent("历史精度 28%（区间 20–37）· n=111");
    expect(m1).toHaveTextContent("样本外");
    expect(m1).not.toHaveTextContent("样本内");
    expect(m2).toHaveTextContent("低置信");
    expect(m2).toHaveTextContent("样本内");
    expect(m2).not.toHaveTextContent("触发");
    expect(within(m3!).getByText("数据不可用")).toBeInTheDocument();
    expect(m3).toHaveTextContent("1 个条件无数据，按 0 分计，得分偏低");
    expect(m1).not.toHaveTextContent("得分偏低");
    expect(m3).toHaveTextContent("n=18 · 样本不足，不给精度");
    expect(m4).toHaveTextContent("历史 n=0");
  });

  it("没有样本时不标样本内外：没有数字可标", () => {
    const m4 = models(show())[3];
    expect(m4).not.toHaveTextContent("样本内");
    expect(m4).not.toHaveTextContent("样本外");
  });

  it("组合库摘要与命中的组合", () => {
    const root = show();
    expect(root).toHaveTextContent("已激活 2 / 240 个组合");
    const hits = within(root).getByRole("list", { name: "当前命中的组合" });
    expect(hits).toHaveTextContent("放量 + 长影线 + CVD 背离");
    expect(hits).toHaveTextContent("见顶");
  });

  it("没有命中组合时直说", () => {
    const root = show({ combos: { ...suspected.combos!, active_hits: [] } });
    expect(within(root).queryByRole("list", { name: "当前命中的组合" })).toBeNull();
    expect(root).toHaveTextContent("这根 K 线没有命中已激活的组合");
  });

  it("口径小字：自定基线的版本、相邻样本不独立、不合成总概率", () => {
    const root = show();
    expect(root).toHaveTextContent("自定基线（pivot-models-v1）");
    expect(root).toHaveTextContent("相邻几次往往不独立");
    expect(root).toHaveTextContent("不合成总概率");
    expect(root).toHaveTextContent("收盘那一刻拐点就已经确认的不算");
    expect(root.textContent).not.toMatch(/预测|准确率|胜率/);
  });

  it("门槛不成立：条件标未评估，不显示成未命中", () => {
    const root = show({
      fired_high: 0,
      models: suspected.models.map((m) => ({
        ...m,
        kind: null,
        score: 0,
        fired: false,
        features: m.features.map((f) => ({ ...f, hit: null, value: null })),
      })),
    });
    expect(root).toHaveTextContent("没有创阶段新高或新低");
    expect(root).not.toHaveTextContent("个模型触发");
    expect(models(root)[0]).toHaveTextContent("得分 未评估 / 阈值 100");
    expect(root).not.toHaveTextContent("得分 0");
    expect(within(models(root)[0]!).getAllByText("未评估", { selector: ".susp__status" })).toHaveLength(3);
    expect(root).not.toHaveTextContent("不成立");
  });

  it("不可用：给原因；没给原因时有兜底", () => {
    const off = { available: false, models: [], combos: null, fired_high: 0 };
    expect(show({ ...off, reason: "正在补算历史 4H K 线，还剩 59 根" })).toHaveTextContent("还剩 59 根");
    expect(screen.queryByRole("list")).toBeNull();
  });

  it("标了可用却没有模型：按暂无数据显示，不报错", () => {
    expect(show({ models: [], combos: null })).toHaveTextContent("暂不可用");
  });
});
