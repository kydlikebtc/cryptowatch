import { readFileSync } from "node:fs";
import { resolve } from "node:path";

import { screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { panel, renderTerminal } from "../../test/terminal.tsx";

/** 卡片上的口径文字要和服务端的算法一致：文字里写了数字的，和规则文件对一遍，规则改了这里会红。 */
function rules(name: string): Record<string, unknown> {
  const file = resolve(process.cwd(), "../services/market/src/market/rules", name);
  return JSON.parse(readFileSync(file, "utf8")) as Record<string, unknown>;
}

/** 某个指标标签外层的悬停说明；点按看到的是同一段。 */
function hintOf(root: HTMLElement, label: string): string {
  const tip = within(root).getByText(label);
  const text = tip.closest<HTMLElement>("[title]")?.title ?? "";
  expect(tip.closest(".tip")).toHaveAttribute("aria-description", text);
  return text;
}

describe("永续基差卡的说明", () => {
  it("24h 区间与折线每 5 分钟取一点，不是逐分钟极值；间隔与规则文件一致", async () => {
    await renderTerminal();
    const card = panel("永续基差");
    const { basis } = rules("v1.json") as {
      readonly basis: { readonly series_step_min: number; readonly min_stats_coverage: number };
    };
    const every = `每 ${basis.series_step_min} 分钟取一点`;
    expect(hintOf(card, "24h 区间")).toBe(`${every}的最低与最高，不是逐分钟极值`);
    // 30 日均值、z 值与折线用的是同一份抽样历史，不能只说折线。
    expect(within(card).getByText(/折线的历史/)).toHaveTextContent(`历史${every}`);
    expect(basis.min_stats_coverage).toBe(0.9);
    expect(hintOf(card, "30 日 z 值")).toContain("近 30 日的历史不到九成时为空");
  });
});

describe("期权指标的说明", () => {
  it("7 日偏度写明是在前后两个交割日之间插值，不是取最接近的一个", async () => {
    await renderTerminal();
    const kpi = within(screen.getByRole("region", { name: "关键指标" })).getByRole("group", { name: "期权波动率 DVOL" });
    for (const text of [kpi.title, hintOf(panel("期权 · Deribit"), "25Δ 偏度 (7 日)")]) {
      expect(text).toContain("在 7 日前后两个交割日之间按剩余时间插值");
      expect(text).toContain("只有一侧时取那一个");
      expect(text).not.toContain("最接近");
    }
  });

  it("痛点磁吸写明看的是哪个交割日", async () => {
    await renderTerminal();
    const kpi = within(screen.getByRole("region", { name: "关键指标" })).getByRole("group", { name: "痛点磁吸" });
    expect(kpi.title).toContain("取 7 天内到期、持仓最大的交割日");
  });
});

describe("持仓归因与挂单墙的门槛", () => {
  it("文字里的「20 个」「一成」与规则文件一致", async () => {
    await renderTerminal();
    const { oi, spot } = rules("v1.json") as {
      readonly oi: { readonly min_hours: number };
      readonly spot: { readonly wall_stable_min_ratio: number };
    };
    // 「不到 20 个」这句只在归因为空时出现，文字本身在 OiCard.test 里核对。
    expect(oi.min_hours).toBe(20);
    expect(spot.wall_stable_min_ratio).toBe(0.1);
    expect(panel("现货主动净买卖")).toHaveTextContent("不少于本轮的一成");
  });
});
