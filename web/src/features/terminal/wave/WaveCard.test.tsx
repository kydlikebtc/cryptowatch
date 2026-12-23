import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import type { PriceTick, WaveInfo } from "../../../contract/index.ts";
import { blockFixture } from "../../../test/fixtures.ts";
import { FIXTURE_NOW_MS } from "../../../test/render.tsx";
import { panel, renderTerminal } from "../../../test/terminal.tsx";

const range = blockFixture("range");
const TICK: PriceTick = { symbol: "BTC", price: 97_200, ts_ms: FIXTURE_NOW_MS - 500 };

function withWave(patch: Partial<WaveInfo>) {
  return { ...range, payload: { ...range.payload, wave: { ...range.payload.wave, ...patch } } };
}

function lamps(card: HTMLElement): HTMLElement[] {
  return within(within(card).getByRole("list", { name: "波段阶段" })).getAllByRole("listitem");
}

describe("终端页 · 波段状态", () => {
  it("六盏阶段灯只亮当前阶段，并给出方向、提示与阶段时长", async () => {
    await renderTerminal({ price: TICK });
    const card = panel("波段状态");
    const items = lamps(card);
    expect(items.map((li) => li.textContent)).toEqual([
      "1箱体形成中",
      "2箱体成熟",
      "3破位确认",
      "4流畅延伸",
      "5目标达成 / 窗口结束",
      "6破位失败",
    ]);
    expect(items.filter((li) => li.getAttribute("aria-current") === "step")).toEqual([items[1]]);
    const now = within(card).getByTestId("wave-now");
    expect(now).toHaveTextContent("箱体成熟");
    expect(now).toHaveTextContent("无方向");
    expect(card).toHaveTextContent("箱龄已过历史中位数，盯住上下破位确认位，放量收盘越线再跟");
    expect(card).toHaveTextContent("本阶段已 10 小时 · 同阶段历史中位 26 小时（6 段）");
    expect(card).toHaveTextContent("自定基线（structure-rules-v1）");
  });

  it("波段依据的 4H 箱体五个价位，带距现价", async () => {
    await renderTerminal({ price: TICK });
    const rows = within(within(panel("波段状态")).getByRole("table", { name: "波段依据的价位" })).getAllByRole("row");
    expect(rows.slice(1).map((row) => row.textContent)).toEqual([
      "上破确认位99,300+2.16%",
      "上沿98,600+1.44%",
      "中轴97,2000.00%",
      "下沿95,800−1.44%",
      "下破确认位95,100−2.16%",
    ]);
  });

  it("助推因子：不可用的那一项明确标出并给出原因", async () => {
    await renderTerminal();
    const list = within(panel("波段状态")).getByRole("list", { name: "助推因子" });
    const items = within(list).getAllByRole("listitem");
    expect(items).toHaveLength(6);
    expect(items[0]).toHaveTextContent("永续净买 24hz +1.24永续主动买盘高于 30 日常态");
    expect(items[3]).toHaveTextContent("DVOL 一年分位38 分位");
    const off = items[5]!;
    expect(off).toHaveTextContent("BTC 与纳指联动不可用未接入：暂无已核实的数据源");
    expect(off).toHaveClass("boost--off");
    expect(items.filter((li) => li.textContent.includes("不可用"))).toEqual([off]);
  });

  it("等待新箱体（null 阶段）：一盏都不亮，不编造价位与时长", async () => {
    await renderTerminal({
      range: withWave({
        wave: { dir: 0, phase: null, phase_code: null, phase_label: "等待新箱体", tip: "暂无可依据的 4H 箱体" },
        phase_duration: { cur_h: null, median_h: null, n: 0 },
        range: null,
      }),
    });
    const card = panel("波段状态");
    expect(lamps(card).some((li) => li.hasAttribute("aria-current"))).toBe(false);
    expect(within(card).getByTestId("wave-now")).toHaveTextContent("等待新箱体");
    expect(card).toHaveTextContent("暂无可依据的 4H 箱体");
    expect(within(card).queryByRole("table")).not.toBeInTheDocument();
    expect(card).not.toHaveTextContent("本阶段已");
  });

  it("等待新箱体但服务端还带着上一个箱体：只说它已结束，不再列早被越过的确认位（评审 U-3）", async () => {
    await renderTerminal({
      price: TICK,
      range: withWave({
        wave: { dir: 0, phase: null, phase_code: null, phase_label: "等待新箱体", tip: "暂无可依据的 4H 箱体" },
        phase_duration: { cur_h: null, median_h: null, n: 0 },
      }),
    });
    const card = panel("波段状态");
    expect(within(card).queryByRole("table", { name: "波段依据的价位" })).not.toBeInTheDocument();
    expect(card).not.toHaveTextContent("上破确认位");
    expect(within(card).getByTestId("wave-prev-box")).toHaveTextContent("前一个 4H 箱体 95,800 – 98,600 已结束");
  });

  it("实时价延迟时不拿旧价算距现价（评审 U-4）", async () => {
    await renderTerminal({ price: { ...TICK, ts_ms: FIXTURE_NOW_MS - 60_000 } });
    const rows = within(within(panel("波段状态")).getByRole("table", { name: "波段依据的价位" })).getAllByRole("row");
    expect(rows[1]).toHaveTextContent("上破确认位99,300—");
  });

  it("破位失败：写成「向下破位失败」，不单放一个容易被读成偏向的方向记号（评审 U-6）", async () => {
    const breakout = range.payload.range_1h.breakout!;
    await renderTerminal({
      range: withWave({
        wave: { dir: -1, phase: 6, phase_code: "failed", phase_label: "破位失败", tip: "" },
        breakout: { ...breakout, dir: -1, failed: true },
      }),
    });
    const now = within(panel("波段状态")).getByTestId("wave-now");
    expect(now).toHaveTextContent("向下破位失败");
    expect(now.querySelector(".dirmark")).toBeNull();
  });

  it("破位后的阶段：点亮对应的灯，显示方向与破位跟踪", async () => {
    const breakout = range.payload.range_1h.breakout!;
    await renderTerminal({
      range: withWave({
        wave: { dir: -1, phase: 3, phase_code: "breakout", phase_label: "破位确认", tip: "" },
        breakout: { ...breakout, dir: -1, brk_px: 95_100 },
      }),
    });
    const card = panel("波段状态");
    expect(lamps(card)[2]).toHaveAttribute("aria-current", "step");
    expect(within(card).getByTestId("wave-now")).toHaveTextContent("向下");
    const brk = within(card).getByRole("group", { name: "4H 破位跟踪" });
    expect(brk).toHaveTextContent("向下破位");
    expect(brk).toHaveTextContent("确认位95,100");
  });
});

describe("终端页 · 波段历程抽屉", () => {
  it("点开列出各段（最近的在前），按 Esc 关闭并把焦点还给按钮", async () => {
    const user = userEvent.setup();
    await renderTerminal();
    const card = panel("波段状态");
    const open = within(card).getByRole("button", { name: "波段历程（6 段）" });
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    await user.click(open);
    const dialog = screen.getByRole("dialog", { name: "波段历程" });
    expect(within(dialog).getByRole("button", { name: "关闭" })).toHaveFocus();
    const rows = within(dialog).getAllByRole("row").slice(1);
    expect(rows).toHaveLength(6);
    expect(rows[0]).toHaveTextContent(/箱体形成中.*无方向.*20 小时.*\+0\.35%/);
    expect(rows[1]).toHaveTextContent(/目标达成.*向上.*32 小时.*\+0\.90%/);
    expect(rows[5]).toHaveTextContent(/箱体形成中.*44 小时.*\+0\.42%/);
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(open).toHaveFocus();
  });

  it("关闭按钮与点遮罩都能关", async () => {
    const user = userEvent.setup();
    await renderTerminal();
    const open = within(panel("波段状态")).getByRole("button", { name: /波段历程/ });
    await user.click(open);
    await user.click(screen.getByRole("button", { name: "关闭" }));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    await user.click(open);
    await user.click(screen.getByTestId("drawer-backdrop"));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("还没有历程时按钮不可用", async () => {
    await renderTerminal({ range: withWave({ history: [] }) });
    expect(within(panel("波段状态")).getByRole("button", { name: "波段历程（暂无）" })).toBeDisabled();
  });
});
