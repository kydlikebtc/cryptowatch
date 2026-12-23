import { within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import type { PivotLevel } from "../../../contract/index.ts";
import { blockFixture, p4Fixture } from "../../../test/fixtures.ts";
import { panel, renderTerminal } from "../../../test/terminal.tsx";
import { confirmedLatestFirst, pendingProgress } from "./pivotsModel.ts";

const pivots = blockFixture("pivots");
const SMALL = pivots.payload.levels[0]!;

function withLevels(levels: readonly PivotLevel[]) {
  return { ...pivots, payload: { ...pivots.payload, levels: [...levels] } };
}

describe("pivotsModel", () => {
  it("已确认拐点最新的排最前，不改动原数组", () => {
    const sorted = confirmedLatestFirst(SMALL.confirmed);
    expect(sorted.map((p) => p.price)).toEqual([98_600, 95_800, 98_240, 92_150, 94_480]);
    expect(SMALL.confirmed[0]!.price).toBe(94_480);
  });

  it("未确认极值的进度：回撤 ÷ 所需回撤，超过时封顶", () => {
    expect(pendingProgress(SMALL.pending!)).toEqual({
      pct: 49.825,
      reached: false,
      text: "已回撤 1.00 / 需 2.0 × ATR（50%）",
    });
    expect(pendingProgress({ ...SMALL.pending!, retrace_atr: 3 }).pct).toBe(100);
  });

  it("回撤已够但还没确认（换腿那根 K 线不参与判定）：说明在等下一根收盘，不只写一个 100%（评审 U-12）", () => {
    const reached = pendingProgress({ ...SMALL.pending!, retrace_atr: 2.5, need_atr: 2 });
    expect(reached).toEqual({
      pct: 100,
      reached: true,
      text: "已回撤 2.50 / 需 2.0 × ATR · 已达确认幅度，待下一根收盘确认",
    });
    expect(pendingProgress({ ...SMALL.pending!, retrace_atr: 2, need_atr: 2 }).reached).toBe(true);
    expect(pendingProgress({ ...SMALL.pending!, retrace_atr: 1.99, need_atr: 2 }).reached).toBe(false);
  });
});

describe("终端页 · 三级拐点", () => {
  it("小 / 中 / 大三级各自列出周期、确认倍数与波动单位", async () => {
    await renderTerminal();
    const card = panel("三级拐点");
    const small = within(card).getByRole("group", { name: "小级别拐点" });
    expect(small).toHaveTextContent("4H · 回撤 2.0 × ATR 确认 · 波动单位 963.4");
    expect(within(card).getByRole("group", { name: "中级别拐点" })).toHaveTextContent(
      "日线 · 回撤 2.0 × ATR 确认 · 波动单位 2,612",
    );
    expect(within(card).getByRole("group", { name: "大级别拐点" })).toHaveTextContent(
      "周线 · 回撤 1.5 × ATR 确认 · 波动单位 6,480",
    );
    expect(card).toHaveTextContent("自定基线（structure-rules-v1）");
  });

  it("已确认列表：最新的在前，带上一段幅度；第一个拐点没有上一段", async () => {
    await renderTerminal();
    const small = within(panel("三级拐点")).getByRole("group", { name: "小级别拐点" });
    const items = within(within(small).getByRole("list", { name: "已确认拐点" })).getAllByRole("listitem");
    expect(items).toHaveLength(5);
    expect(items[0]).toHaveTextContent(/^高点98,600\+2\.92%2\.91 × ATR\d{2}-\d{2} \d{2}:\d{2} 确认 · 14 小时前$/);
    expect(items[1]).toHaveTextContent(/^低点95,800−2\.48%/);
    expect(items[4]).toHaveTextContent(/^高点94,480—/);
    expect(items[0]).toHaveClass("pv__item--high");
    expect(items[1]).toHaveClass("pv__item--low");
  });

  it("未确认极值：给出候选价位与离确认还差多少", async () => {
    await renderTerminal();
    const small = within(panel("三级拐点")).getByRole("group", { name: "小级别拐点" });
    const pending = within(small).getByTestId("pivot-pending-small");
    expect(pending).toHaveTextContent("未确认低点96,420");
    expect(within(pending).getByRole("img", { name: "已回撤 1.00 / 需 2.0 × ATR（50%）" })).toBeInTheDocument();
  });

  it("未确认极值旁的时间注明是「所在 K 线」的开盘时刻，不让人读成极值出现的时刻（评审 U-10）", async () => {
    await renderTerminal();
    const pending = within(panel("三级拐点")).getByTestId("pivot-pending-small");
    const when = within(pending).getByTestId("pivot-pending-when");
    expect(when).toHaveTextContent(/^所在 K 线 \d{2}-\d{2} \d{2}:\d{2} 起$/);
    expect(when).toHaveAttribute("title", "极值所在那根 4H K 线的开盘时刻，不是极值出现的时刻");
  });

  it("疑似拐点不可用：给出服务端的原因，不留空白", async () => {
    await renderTerminal();
    const row = within(panel("三级拐点")).getByTestId("pivot-suspected");
    expect(row).toHaveTextContent("疑似拐点（提前预警）");
    expect(row).toHaveTextContent("第 5 期");
  });

  it("空状态：没有已确认拐点、没有未确认极值、K 线不足", async () => {
    await renderTerminal({ pivots: withLevels([{ ...SMALL, confirmed: [], pending: null, unit_usd: null }]) });
    const small = within(panel("三级拐点")).getByRole("group", { name: "小级别拐点" });
    expect(small).toHaveTextContent("波动单位 积累中");
    expect(small).toHaveTextContent("还没有已确认的拐点");
    expect(small).toHaveTextContent("暂无未确认的极值");
  });

  it("疑似拐点不可用又没给原因时的兜底", async () => {
    const suspected = { ...pivots.payload.suspected, available: false, reason: null };
    await renderTerminal({ pivots: { ...pivots, payload: { ...pivots.payload, suspected } } });
    expect(within(panel("三级拐点")).getByTestId("pivot-suspected")).toHaveTextContent("暂不可用");
  });

  it("疑似拐点可用：三级拐点照旧，下面接四模型视图", async () => {
    await renderTerminal({ pivots: p4Fixture("pivots") });
    const card = panel("三级拐点");
    expect(within(card).getAllByRole("list", { name: "已确认拐点" })).toHaveLength(3);
    const view = within(card).getByRole("region", { name: "疑似拐点" });
    expect(view).toHaveTextContent("1 / 4 个模型触发");
    expect(within(view).getAllByTestId("suspect-model")).toHaveLength(4);
  });

  it("pivots 块暂无数据 / 延迟", async () => {
    const view = await renderTerminal({ pivots: null });
    expect(within(panel("三级拐点")).getByText("暂无数据")).toBeInTheDocument();
    view.unmount();
    // pivots 每 900 秒一轮：超过 1.5 倍才算延迟。
    await renderTerminal({ nowMs: pivots.generated_ms + 1_400_000 });
    expect(within(panel("三级拐点")).getByText("数据延迟")).toBeInTheDocument();
  });
});
