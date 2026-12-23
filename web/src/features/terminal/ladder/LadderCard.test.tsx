import { act, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { parseEnvelope } from "../../../contract/index.ts";
import type { PriceTick } from "../../../contract/index.ts";
import { TerminalPage } from "../../../pages/TerminalPage.tsx";
import { blockFixture, rawLegacyFixture } from "../../../test/fixtures.ts";
import { FIXTURE_NOW_MS, fakeServices, renderWithApp } from "../../../test/render.tsx";
import type { FakeOptions } from "../../../test/render.tsx";
import { panel, renderTerminal as renderPage } from "../../../test/terminal.tsx";

const ladder = blockFixture("ladder");
const TICK: PriceTick = { symbol: "BTC", price: 97_433.1, ts_ms: FIXTURE_NOW_MS - 500 };

/** 这个文件只看行情侧：链上侧的块固定为没有数据；两块合并的用例在 LadderMerge.test.tsx。 */
const renderTerminal = (opts: FakeOptions = {}) => renderPage({ chain_ladder: null, ...opts });

function withPayload(patch: Partial<typeof ladder.payload>) {
  return { ...ladder, payload: { ...ladder.payload, ...patch } };
}

function rowKinds(): string[] {
  const list = within(panel("价格梯度图")).getByRole("list");
  return [...list.children].map((li) => (li as HTMLElement).dataset["testid"] ?? "gap");
}

describe("终端页 · 价格梯度图", () => {
  it("两侧都排出来：左「已发生」、右「未发生」，步长随跨度自适应", async () => {
    await renderTerminal();
    const card = panel("价格梯度图");
    // 55 条未发生 + 11 条已发生，全部落在现价 ±15% 内。
    expect(within(card).getByTestId("ladder-meta")).toHaveTextContent("每档 $1000 · 66 条 · 折叠 6 · 现价 ±15% 内");
    expect(within(card).getByTestId("ladder-price-row")).toHaveTextContent("现价97,412.50快照价");
    expect(card).toHaveTextContent("自定基线");
    const first = within(card).getAllByTestId("ladder-bucket")[0]!;
    expect(first).toHaveTextContent("108,000");
    expect(first).toHaveTextContent("+11.38%");
    expect(first).toHaveTextContent("大级别高点");
    // P1 时左侧的「第 3 期」占位已经撤掉。
    expect(within(card).queryByRole("complementary")).not.toBeInTheDocument();
    expect(card).not.toHaveTextContent("第 3 期");
  });

  it("已发生的条目标出方向与距今多久；明细里有发生时间", async () => {
    const user = userEvent.setup();
    await renderTerminal();
    const card = panel("价格梯度图");
    const pivot = within(card).getByRole("button", { name: "大级别高点，108,400，已确认拐点，阻力，偏空，40 天前" });
    expect(pivot).toHaveTextContent("▼");
    expect(pivot).toHaveTextContent("40 天前");
    const brk = within(card).getByRole("button", { name: /^1H 向上破位位，97,275，破位与目标，支撑，偏多，5 小时前/ });
    expect(brk).toHaveTextContent("▲");
    await user.hover(brk);
    const tip = within(card).getByRole("tooltip");
    expect(tip).toHaveTextContent("方向偏多 / 向上");
    expect(tip).toHaveTextContent(/发生时间\d{2}-\d{2} \d{2}:\d{2} · 5 小时前/);
    expect(tip).toHaveTextContent("量能倍数1.82");
  });

  it("已确认拐点的时间是确认时刻：明细里写「确认时间」，不写成「发生时间」（评审 U-10）", async () => {
    const user = userEvent.setup();
    await renderTerminal();
    const card = panel("价格梯度图");
    await user.hover(
      within(card).getByRole("button", { name: "大级别高点，108,400，已确认拐点，阻力，偏空，40 天前" }),
    );
    const tip = within(card).getByRole("tooltip");
    expect(tip).toHaveTextContent(/确认时间\d{2}-\d{2} \d{2}:\d{2} · 40 天前/);
    expect(tip).not.toHaveTextContent("发生时间");
  });

  it("同一档里已发生的条目按发生时间从近到远排", async () => {
    await renderTerminal();
    const buckets = within(panel("价格梯度图")).getAllByTestId("ladder-bucket");
    const bucket = buckets.find((row) => row.textContent.includes("币安多单被套区"))!;
    const labels = within(bucket)
      .getAllByRole("button")
      .map((button) => button.getAttribute("aria-label")!)
      .filter((label) => label.includes("前"))
      .map((label) => label.split("，")[0]);
    // 98,000 档：被套区与小级别高点（98,600）同刻（14 小时前）→ 保持优先级顺序；其后是 1H 背离、更早的小级别高点。
    expect(labels).toEqual(["币安多单被套区", "小级别高点", "1H 看跌背离", "小级别高点"]);
  });

  it("现价行随实时价移动", async () => {
    const { services } = await renderTerminal({ price: TICK });
    const before = rowKinds().indexOf("ladder-price-row");
    expect(within(panel("价格梯度图")).getByTestId("ladder-price-row")).toHaveTextContent("97,433.10实时");
    act(() => {
      services.priceStore.apply({ ...TICK, price: 101_500, ts_ms: TICK.ts_ms + 1000 });
    });
    const after = rowKinds().indexOf("ladder-price-row");
    expect(after).toBeLessThan(before);
    expect(within(panel("价格梯度图")).getByTestId("ladder-price-row")).toHaveTextContent("101,500.00");
  });

  it("价格延迟时现价行也标出", async () => {
    const services = fakeServices({ price: TICK });
    services.clock.nowMs += 10_001;
    renderWithApp(<TerminalPage />, { services, route: "/terminal" });
    const row = await screen.findByTestId("ladder-price-row");
    expect(row).toHaveTextContent("价格延迟");
    expect(row).toHaveClass("lrow--price-delayed");
  });

  it("类别开关按两侧分组（含新类别）：关掉后该类别的条目消失，再点恢复；全关时说明", async () => {
    const user = userEvent.setup();
    await renderTerminal();
    const card = panel("价格梯度图");
    const toggles = within(card).getByRole("group", { name: "类别开关" });
    expect(within(toggles).getAllByRole("button")).toHaveLength(8);
    expect(toggles).toHaveTextContent(/未发生.*动态箱体.*已发生.*背离与套单.*已确认拐点.*破位与目标/);
    const wall = within(toggles).getByRole("button", { name: /现货挂单墙/ });
    expect(wall).toHaveAttribute("aria-pressed", "true");
    expect(wall).toHaveTextContent("6");
    expect(within(card).getAllByText("现货卖墙").length).toBeGreaterThan(0);
    await user.click(wall);
    expect(wall).toHaveAttribute("aria-pressed", "false");
    expect(within(card).queryByText("现货卖墙")).not.toBeInTheDocument();
    expect(within(card).getByTestId("ladder-meta")).toHaveTextContent("60 条");
    await user.click(wall);
    expect(within(card).getAllByText("现货卖墙").length).toBeGreaterThan(0);
    const pivots = within(toggles).getByRole("button", { name: /已确认拐点/ });
    expect(pivots).toHaveTextContent("8");
    await user.click(pivots);
    expect(within(card).queryByText("大级别高点")).not.toBeInTheDocument();
    await user.click(pivots);
    for (const button of within(toggles).getAllByRole("button")) await user.click(button);
    expect(within(card).getByText("所有类别都已关闭")).toBeInTheDocument();
  });

  it("悬停显示条目的键值明细，移开消失", async () => {
    const user = userEvent.setup();
    await renderTerminal();
    const card = panel("价格梯度图");
    const chip = within(card).getByRole("button", { name: /^裸 POC（月），99,850/ });
    await user.hover(chip);
    const tip = within(card).getByRole("tooltip");
    expect(tip).toHaveTextContent("裸 POC（月）99,850");
    expect(tip).toHaveTextContent("周期月线");
    expect(tip).toHaveTextContent("阻力 · 强度强 · 优先级 84");
    // 未发生的条目没有发生时间与方向。
    expect(tip).not.toHaveTextContent("发生时间");
    await user.unhover(chip);
    expect(within(card).queryByRole("tooltip")).not.toBeInTheDocument();
  });

  it("点击固定明细（触屏可用），再点一次或按 Esc 关闭", async () => {
    const user = userEvent.setup();
    await renderTerminal();
    const card = panel("价格梯度图");
    const chip = within(card).getByRole("button", { name: /^现货卖墙，98,500/ });
    await user.click(chip);
    expect(chip).toHaveAttribute("aria-expanded", "true");
    expect(within(card).getByRole("tooltip")).toHaveTextContent("名义金额$40.6M");
    await user.click(chip);
    expect(within(card).queryByRole("tooltip")).not.toBeInTheDocument();
    await user.click(chip);
    await user.unhover(chip);
    expect(within(card).getByRole("tooltip")).toBeInTheDocument();
    await user.keyboard("{Escape}");
    expect(within(card).queryByRole("tooltip")).not.toBeInTheDocument();
  });

  it("每档每侧最多 5 条，超出的折叠并报数", async () => {
    const upcoming = Array.from({ length: 8 }, (_, i) => ({
      ...ladder.payload.upcoming[0]!,
      price: 97_010 + i,
      label: `条目${i}`,
      priority: 50 + i,
    }));
    await renderTerminal({ ladder: withPayload({ upcoming, past: [] }) });
    const card = panel("价格梯度图");
    const bucket = within(card).getByTestId("ladder-bucket");
    expect(within(bucket).getAllByRole("button")).toHaveLength(5);
    expect(bucket).toHaveTextContent("+3");
    expect(within(card).getByTestId("ladder-meta")).toHaveTextContent("每档 $100 · 8 条 · 折叠 3");
  });

  it("本轮没有条目 / 块里没有现价", async () => {
    await renderTerminal({ ladder: withPayload({ upcoming: [], past: [], price: null }) });
    const card = panel("价格梯度图");
    expect(within(card).getByText("本轮没有结构条目")).toBeInTheDocument();
    expect(within(card).queryByTestId("ladder-price-row")).not.toBeInTheDocument();
  });
});

describe("终端页 · 价格梯度图 · 视野截断", () => {
  it("默认只显示现价 ±view_pct% 内的条目并报出视野外有多少；「显示全部」切换", async () => {
    const user = userEvent.setup();
    await renderTerminal({ ladder: withPayload({ view_pct: 3 }) });
    const card = panel("价格梯度图");
    const meta = within(card).getByTestId("ladder-meta");
    // 现价 97,412.5 的 ±3% 是 94,490.1 – 100,334.9：未发生 38 条 + 已发生 7 条在内，其余 21 条在外。
    expect(meta).toHaveTextContent("每档 $250 · 45 条");
    expect(meta).toHaveTextContent("现价 ±3% 外另有 21 条");
    expect(within(card).queryByText("大级别高点")).not.toBeInTheDocument();
    const all = within(card).getByRole("button", { name: "显示全部" });
    expect(all).toHaveAttribute("aria-pressed", "false");
    await user.click(all);
    expect(all).toHaveAttribute("aria-pressed", "true");
    expect(meta).toHaveTextContent("每档 $1000 · 66 条 · 折叠 6 · 全部价位");
    expect(within(card).getByText("大级别高点")).toBeInTheDocument();
    await user.click(all);
    expect(meta).toHaveTextContent("45 条");
  });

  it("截断跟着实时价走：现价移动后原先视野外的条目进入视野", async () => {
    const { services } = await renderTerminal({ ladder: withPayload({ view_pct: 3 }), price: TICK });
    const card = panel("价格梯度图");
    expect(within(card).queryByText("大级别高点")).not.toBeInTheDocument();
    act(() => {
      services.priceStore.apply({ ...TICK, price: 106_000, ts_ms: TICK.ts_ms + 1000 });
    });
    expect(within(card).getByText("大级别高点")).toBeInTheDocument();
  });

  it("视野内一条都没有时提示可以切到「显示全部」", async () => {
    const far = [{ ...ladder.payload.upcoming[0]!, price: 150_000, label: "远处" }];
    await renderTerminal({ ladder: withPayload({ upcoming: far, past: [] }) });
    const card = panel("价格梯度图");
    expect(within(card).getByText(/现价 ±15% 内没有条目/)).toBeInTheDocument();
    expect(within(card).getByTestId("ladder-meta")).toHaveTextContent("现价 ±15% 外另有 1 条");
  });

  it("没有现价时无从截断：全部排出来，「显示全部」不可用", async () => {
    await renderTerminal({ ladder: withPayload({ view_pct: 3, price: null }) });
    const card = panel("价格梯度图");
    expect(within(card).getByTestId("ladder-meta")).toHaveTextContent("66 条");
    expect(within(card).getByRole("button", { name: "显示全部" })).toBeDisabled();
  });
});

describe("终端页 · 价格梯度图 · 旧版 payload", () => {
  it("ladder-1.0（没有已发生一侧、没有 view_pct）仍能画：单列，视野用默认值", async () => {
    const legacy = parseEnvelope("ladder", rawLegacyFixture("ladder-1.0"));
    await renderTerminal({ ladder: legacy });
    const card = panel("价格梯度图");
    expect(within(card).getByTestId("ladder-meta")).toHaveTextContent(`${legacy.payload.upcoming.length} 条`);
    expect(within(card).getByTestId("ladder-meta")).toHaveTextContent("现价 ±15% 内");
    expect(card).not.toHaveTextContent("已发生");
    expect(within(card).getByRole("group", { name: "类别开关" })).not.toHaveTextContent("未发生");
  });
});
