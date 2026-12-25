import { act, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import type { Breakout, PriceTick, RangeInfo } from "../../../contract/index.ts";
import { blockFixture, p6Fixture } from "../../../test/fixtures.ts";
import { FIXTURE_NOW_MS } from "../../../test/render.tsx";
import { panel, renderTerminal } from "../../../test/terminal.tsx";

const range = blockFixture("range");
const TICK: PriceTick = { symbol: "BTC", price: 97_433.1, ts_ms: FIXTURE_NOW_MS - 500 };
const BREAKOUT = range.payload.range_1h.breakout!;

function withRange(patch: { readonly range_4h?: Partial<RangeInfo>; readonly range_1h?: Partial<RangeInfo> }) {
  return {
    ...range,
    payload: {
      ...range.payload,
      range_4h: { ...range.payload.range_4h, ...patch.range_4h },
      range_1h: { ...range.payload.range_1h, ...patch.range_1h },
    },
  };
}

function with1hBreakout(patch: Partial<Breakout>) {
  return withRange({ range_1h: { breakout: { ...BREAKOUT, ...patch } } });
}

describe("终端页 · 4H 动态箱体（有箱体）", () => {
  it("箱体概况、五价位与距现价、位置条", async () => {
    await renderTerminal({ price: TICK });
    const card = panel("4H 动态箱体");
    expect(card).toHaveTextContent("95,800 – 98,600");
    expect(card).toHaveTextContent("箱宽 2,800（2.98 × ATR）");
    expect(card).toHaveTextContent("已持续 54 小时");
    const rows = within(within(card).getByRole("table", { name: "4H 箱体五价位" })).getAllByRole("row");
    expect(rows.slice(1).map((row) => row.textContent)).toEqual([
      "上沿98,600+1.20%",
      "VAH98,050+0.63%",
      "POC97,350−0.09%",
      "VAL96,500−0.96%",
      "下沿95,800−1.68%",
    ]);
    // (97,433.1 − 95,800) ÷ 2,800 = 58.3%
    const bar = within(card).getByRole("img", { name: "现价位于箱体的 58.3% 处，现价在价值区内" });
    expect(bar).toBeInTheDocument();
    expect(within(card).getByTestId("range-pos-4h")).toHaveTextContent("位置 58.3% · 现价在价值区内实时");
  });

  it("位置跟着实时价走：探出上沿时如实标出", async () => {
    const { services } = await renderTerminal({ price: TICK });
    act(() => {
      services.priceStore.apply({ ...TICK, price: 98_880, ts_ms: TICK.ts_ms + 1000 });
    });
    const pos = within(panel("4H 动态箱体")).getByTestId("range-pos-4h");
    expect(pos).toHaveTextContent("位置 110.0% · 现价探出上沿，尚未收盘确认");
  });

  it("没有实时价：位置用块里生成时刻的读数并注明，距现价显示占位", async () => {
    await renderTerminal();
    const card = panel("4H 动态箱体");
    expect(within(card).getByTestId("range-pos-4h")).toHaveTextContent("位置 57.6% · 现价在价值区内生成时刻");
    expect(within(card).getAllByRole("row")[1]).toHaveTextContent("上沿98,600—");
  });

  it("实时价已延迟：不再拿旧价现算，位置退回块里的读数并说明，距现价不显示（评审 U-4）", async () => {
    await renderTerminal({ price: { ...TICK, price: 96_000, ts_ms: FIXTURE_NOW_MS - 60_000 } });
    const card = panel("4H 动态箱体");
    const pos = within(card).getByTestId("range-pos-4h");
    expect(pos).toHaveTextContent("位置 57.6% · 现价在价值区内");
    expect(pos).toHaveTextContent("价格延迟 · 生成时刻");
    expect(pos).not.toHaveTextContent("实时");
    expect(within(card).getAllByRole("row")[1]).toHaveTextContent("上沿98,600—");
    expect(card).toHaveTextContent("实时价延迟或没有时，位置用生成时刻的读数，距现价不显示");
  });

  it("位置读数与成交量分布都缺时不编造", async () => {
    await renderTerminal({
      range: withRange({
        range_4h: { pos_range_pct: null, dev_state: null, vah: null, poc: null, val: null, width_atr: null },
      }),
    });
    const card = panel("4H 动态箱体");
    expect(within(card).getByTestId("range-pos-4h")).toHaveTextContent("暂时取不到现价，无法标出位置");
    expect(card).toHaveTextContent("箱宽 2,800 ·");
    expect(within(card).getAllByRole("row")[2]).toHaveTextContent("VAH——");
  });

  it("持续时间对比历史分布：结论来自数据，口径小字注明规则版本", async () => {
    await renderTerminal();
    const card = panel("4H 动态箱体");
    expect(within(card).getByRole("img", { name: /已持续 54 小时.*历史 7 个箱体：中位 44 小时/ })).toBeInTheDocument();
    expect(card).toHaveTextContent("比历史中位数长 22.7%");
    expect(card).toHaveTextContent("已超过历史中位数，箱体偏成熟");
    expect(card).toHaveTextContent("自定基线（structure-rules-v1）");
  });

  it("历史样本不足时不下结论；一个样本都没有时说明", async () => {
    const stats = range.payload.range_4h.duration_stats;
    const view = await renderTerminal({
      range: withRange({ range_4h: { duration_stats: { ...stats, n: 2, verdict: null } } }),
    });
    expect(panel("4H 动态箱体")).toHaveTextContent("历史样本只有 2 个，暂不下结论");
    view.unmount();
    const none = {
      n: 0,
      cur_h: 54,
      median_h: null,
      mean_h: null,
      min_h: null,
      max_h: null,
      vs_med_pct: null,
      verdict: null,
    };
    await renderTerminal({ range: withRange({ range_4h: { duration_stats: none } }) });
    expect(panel("4H 动态箱体")).toHaveTextContent("还没有已结束的箱体可以对比");
  });
});

describe("终端页 · 1H 动态箱体（无箱体）", () => {
  it("显示已等待时长、前箱体与破位跟踪", async () => {
    await renderTerminal({ price: TICK });
    const card = panel("1H 动态箱体");
    expect(card).toHaveTextContent("当前没有 1H 箱体");
    expect(card).toHaveTextContent("已等待 5 小时");
    const prev = within(card).getByRole("group", { name: "前箱体" });
    expect(prev).toHaveTextContent("96,650 – 97,150");
    expect(prev).toHaveTextContent("箱宽 500");
    expect(prev).toHaveTextContent("持续 21 小时");
    expect(prev).toHaveTextContent("向上破位结束");
    const brk = within(card).getByRole("group", { name: "1H 破位跟踪" });
    expect(brk).toHaveTextContent("向上破位");
    expect(brk).toHaveTextContent("确认位97,275");
    expect(brk).toHaveTextContent("5 小时前");
    expect(brk).toHaveTextContent("量能1.82 × 均量 · 温和放量");
    expect(brk).toHaveTextContent("TP197,525+0.09%未到");
    expect(brk).toHaveTextContent("TP297,725+0.30%未到");
    expect(brk).toHaveTextContent("最大延伸0.66 倍箱宽");
    expect(brk).toHaveTextContent("不在黄金窗口");
    // 无箱体时没有「当前」可比，只列历史分布。
    expect(card).toHaveTextContent("历史 9 个箱体：中位 24 小时，最短 13 小时，最长 47 小时");
    expect(within(card).queryByRole("table")).not.toBeInTheDocument();
  });

  it("破位的几种后续：黄金窗口内、目标命中、量能基线不足", async () => {
    await renderTerminal({
      range: with1hBreakout({ in_golden_window: true, tp1_hit: true, vol_rel: null, vol_tag: null, age_h: 9 }),
    });
    const brk = within(panel("1H 动态箱体")).getByRole("group", { name: "1H 破位跟踪" });
    expect(brk).toHaveTextContent("黄金窗口内");
    expect(brk).toHaveTextContent(/TP197,525.*已到/);
    expect(brk).toHaveTextContent(/TP297,725.*未到/);
    expect(brk).toHaveTextContent("量能积累中");
  });

  it("破位失败与向下破位", async () => {
    await renderTerminal({ range: with1hBreakout({ dir: -1, failed: true, vol_tag: "thin", vol_rel: 0.8 }) });
    const brk = within(panel("1H 动态箱体")).getByRole("group", { name: "1H 破位跟踪" });
    expect(brk).toHaveTextContent("向下破位");
    expect(brk).toHaveTextContent("破位失败");
    expect(brk).toHaveTextContent("0.80 × 均量 · 缩量");
    expect(brk).toHaveClass("brk--failed");
  });

  it("从来没有过箱体：没有前箱体也没有等待时长", async () => {
    await renderTerminal({ range: withRange({ range_1h: { prev_range: null, wait_h: null, breakout: null } }) });
    const card = panel("1H 动态箱体");
    expect(card).toHaveTextContent("当前没有 1H 箱体");
    expect(card).toHaveTextContent("还没有出现过可以参考的前箱体");
    expect(within(card).queryByRole("group", { name: "1H 破位跟踪" })).not.toBeInTheDocument();
  });
});

describe("终端页 · 动态箱体 · 新箱体与仍在跟踪的旧破位并存", () => {
  const withPrior = p6Fixture("range");

  it("箱体照常显示，旧破位另起一组，写明是前次、出自哪个箱体", async () => {
    await renderTerminal({ range: withPrior, price: TICK });
    const card = panel("1H 动态箱体");
    expect(card).toHaveTextContent("96,725 – 97,500");
    expect(within(card).getByRole("table", { name: "1H 箱体五价位" })).toBeInTheDocument();
    const prior = within(card).getByRole("group", { name: "1H 前次破位跟踪" });
    expect(prior).toHaveTextContent("前次向下破位");
    expect(prior).toHaveTextContent("黄金窗口内");
    expect(prior).toHaveTextContent("14 小时前");
    expect(prior).toHaveTextContent("原箱体97,560 – 98,330");
    expect(prior).toHaveTextContent("确认位97,367.5");
    expect(prior).toHaveTextContent(/TP196,982.5.*已到/);
    expect(prior).toHaveTextContent("最大延伸1.30 倍箱宽");
    expect(prior).toHaveClass("brk--down");
    // 箱体进行中没有「当前破位」，两组不会混在一起。
    expect(within(card).queryByRole("group", { name: "1H 破位跟踪" })).not.toBeInTheDocument();
  });

  it("没有旧破位时不留空行；另一个周期不受影响", async () => {
    await renderTerminal({ range: withPrior, price: TICK });
    expect(within(panel("4H 动态箱体")).queryByRole("group", { name: /破位跟踪/ })).not.toBeInTheDocument();
  });

  it("旧破位收盘回到箱内：标成破位失败", async () => {
    const info = withPrior.payload.range_1h;
    const tracked = info.prior_breakout!;
    const failed = { ...tracked, breakout: { ...tracked.breakout, failed: true, in_golden_window: false } };
    await renderTerminal({
      range: { ...withPrior, payload: { ...withPrior.payload, range_1h: { ...info, prior_breakout: failed } } },
    });
    const prior = within(panel("1H 动态箱体")).getByRole("group", { name: "1H 前次破位跟踪" });
    expect(prior).toHaveTextContent("破位失败");
    expect(prior).toHaveClass("brk--failed");
  });
});

describe("终端页 · 破位那根 K 线越过 TP1", () => {
  const NOTE = "破位那根越过，未计入";

  it("口径不把那一根计入时说明原因，免得和最大延伸对不上", async () => {
    await renderTerminal({ range: with1hBreakout({ tp1_hit: false, tp1_on_break_bar: true, ext_w: 1.2 }) });
    const brk = within(panel("1H 动态箱体")).getByRole("group", { name: "1H 破位跟踪" });
    expect(brk).toHaveTextContent(`未到（${NOTE}）`);
    expect(brk).toHaveTextContent("最大延伸1.20 倍箱宽");
  });

  it.each([
    ["已计入", { tp1_hit: true, tp1_on_break_bar: true }],
    ["没有越过", { tp1_hit: false, tp1_on_break_bar: false }],
    ["旧快照没有这一项", { tp1_hit: false, tp1_on_break_bar: null }],
  ])("%s时不加说明", async (_name, patch) => {
    await renderTerminal({ range: with1hBreakout(patch) });
    expect(panel("1H 动态箱体")).not.toHaveTextContent(NOTE);
  });
});

describe("终端页 · 动态箱体 · 块状态", () => {
  it("range 块暂无数据 / 延迟时两张箱体卡各自标出", async () => {
    const view = await renderTerminal({ range: null });
    expect(within(panel("4H 动态箱体")).getByText("暂无数据")).toBeInTheDocument();
    expect(within(panel("1H 动态箱体")).getByText("暂无数据")).toBeInTheDocument();
    view.unmount();
    await renderTerminal({ nowMs: range.generated_ms + 100_000 });
    expect(within(panel("4H 动态箱体")).getByText("数据延迟")).toBeInTheDocument();
    expect(within(panel("1H 动态箱体")).getByText("数据延迟")).toBeInTheDocument();
  });
});
