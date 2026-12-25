import { readFileSync } from "node:fs";
import { resolve } from "node:path";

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
  it("两侧都排出来：左「已发生」、右「参考价位」，步长随跨度自适应", async () => {
    await renderTerminal();
    const card = panel("价格梯度图");
    // 59 条参考价位 + 10 条已发生，全部落在现价 ±15% 内。
    expect(within(card).getByTestId("ladder-meta")).toHaveTextContent("每档 $500 · 69 条 · 现价 ±15% 内");
    expect(within(card).getByTestId("ladder-price-row")).toHaveTextContent("现价97,412.50快照价");
    expect(card).toHaveTextContent("自定基线");
    const first = within(card).getAllByTestId("ladder-bucket")[0]!;
    expect(first).toHaveTextContent("103,000");
    expect(first).toHaveTextContent("+5.99%");
    expect(first).toHaveTextContent("预期波动上沿 12-25");
    // P1 时左侧的「第 3 期」占位已经撤掉。
    expect(within(card).queryByRole("complementary")).not.toBeInTheDocument();
    expect(card).not.toHaveTextContent("第 3 期");
  });

  it("已发生的条目标出方向与距今多久；明细里有发生时间", async () => {
    const user = userEvent.setup();
    await renderTerminal();
    const card = panel("价格梯度图");
    const pivot = within(card).getByRole("button", { name: "大级别低点，84,300，已确认拐点，支撑，偏多，12 天前" });
    expect(pivot).toHaveTextContent("▲");
    expect(pivot).toHaveTextContent("12 天前");
    const brk = within(card).getByRole("button", { name: /^1H 向上破位位，97,275，破位与目标，支撑，偏多，5 小时前/ });
    expect(brk).toHaveTextContent("▲");
    await user.hover(brk);
    const tip = within(card).getByRole("tooltip");
    expect(tip).toHaveTextContent("方向偏多 / 向上");
    expect(tip).toHaveTextContent(/发生时间\d{2}-\d{2} \d{2}:\d{2} · 5 小时前/);
    expect(tip).toHaveTextContent("量能1.82 倍（温和放量）");
  });

  it("已确认拐点的时间是确认时刻：明细里写「确认时间」，不写成「发生时间」（评审 U-10）", async () => {
    const user = userEvent.setup();
    await renderTerminal();
    const card = panel("价格梯度图");
    await user.hover(
      within(card).getByRole("button", { name: "大级别低点，84,300，已确认拐点，支撑，偏多，12 天前" }),
    );
    const tip = within(card).getByRole("tooltip");
    expect(tip).toHaveTextContent(/确认时间\d{2}-\d{2} \d{2}:\d{2} · 12 天前/);
    expect(tip).not.toHaveTextContent("发生时间");
  });

  it("HL 大户强平的时间是发现时刻：明细里写「发现时间」，不写成「发生时间」", async () => {
    const user = userEvent.setup();
    await renderTerminal({ chain_ladder: blockFixture("chain_ladder") });
    const card = panel("价格梯度图");
    await user.click(within(card).getByRole("button", { name: /现价 ±\d+% 外|显示全部/ }));
    await user.hover(within(card).getAllByRole("button", { name: /^HL (多头|空头)被强平，/ })[0]!);
    const tip = within(card).getByRole("tooltip");
    expect(tip).toHaveTextContent(/发现时间\d{2}-\d{2} \d{2}:\d{2}/);
    expect(tip).not.toHaveTextContent("发生时间");
  });

  it("同一档里已发生的条目按发生时间从近到远排", async () => {
    const base = ladder.payload.past[0]!;
    const at = (label: string, price: number, hoursAgo: number, priority: number) => ({
      ...base, label, price, priority, time_ms: ladder.generated_ms - hoursAgo * 3_600_000,
    });
    // 价位从高到低给出，时间与优先级都和它不同序：只有按时间排才会得到下面的顺序。
    const past = [at("很早", 98_580, 70, 90), at("中间", 98_560, 28, 40), at("最近", 98_540, 14, 40), at("同刻更优先", 98_520, 14, 60)];
    await renderTerminal({ ladder: withPayload({ upcoming: [], past }) });
    const bucket = within(panel("价格梯度图")).getByTestId("ladder-bucket");
    const labels = within(bucket)
      .getAllByRole("button")
      .map((button) => button.getAttribute("aria-label")!)
      .filter((label) => label.includes("前"))
      .map((label) => label.split("，")[0]);
    expect(labels).toEqual(["同刻更优先", "最近", "中间", "很早"]);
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
    expect(toggles).toHaveTextContent(/参考价位.*动态箱体.*已发生.*背离与套单.*已确认拐点.*破位与目标/);
    const wall = within(toggles).getByRole("button", { name: /现货挂单墙/ });
    expect(wall).toHaveAttribute("aria-pressed", "true");
    expect(wall).toHaveTextContent("10");
    expect(within(card).getAllByText("币安现货卖墙").length).toBeGreaterThan(0);
    await user.click(wall);
    expect(wall).toHaveAttribute("aria-pressed", "false");
    expect(within(card).queryByText("币安现货卖墙")).not.toBeInTheDocument();
    expect(within(card).getByTestId("ladder-meta")).toHaveTextContent("59 条");
    await user.click(wall);
    expect(within(card).getAllByText("币安现货卖墙").length).toBeGreaterThan(0);
    const pivots = within(toggles).getByRole("button", { name: /已确认拐点/ });
    expect(pivots).toHaveTextContent("7");
    await user.click(pivots);
    expect(within(card).queryByText("大级别低点")).not.toBeInTheDocument();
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
    // 参考价位的条目没有发生时间与方向。
    expect(tip).not.toHaveTextContent("发生时间");
    await user.unhover(chip);
    expect(within(card).queryByRole("tooltip")).not.toBeInTheDocument();
  });

  it("点击固定明细（触屏可用），再点一次或按 Esc 关闭", async () => {
    const user = userEvent.setup();
    await renderTerminal();
    const card = panel("价格梯度图");
    const chip = within(card).getByRole("button", { name: /^币安现货卖墙，98,500/ });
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
    // 现价 97,412.5 的 ±3% 是 94,490.1 – 100,334.9：参考价位 42 条 + 已发生 7 条在内，其余 20 条在外。
    expect(meta).toHaveTextContent("每档 $250 · 49 条");
    expect(meta).toHaveTextContent("现价 ±3% 外另有 20 条");
    expect(within(card).queryByText("大级别低点")).not.toBeInTheDocument();
    const all = within(card).getByRole("button", { name: "显示全部" });
    expect(all).toHaveAttribute("aria-pressed", "false");
    await user.click(all);
    expect(all).toHaveAttribute("aria-pressed", "true");
    expect(meta).toHaveTextContent("每档 $500 · 69 条 · 全部价位");
    expect(within(card).getByText("大级别低点")).toBeInTheDocument();
    await user.click(all);
    expect(meta).toHaveTextContent("49 条");
  });

  it("截断跟着实时价走：现价移动后原先视野外的条目进入视野", async () => {
    const { services } = await renderTerminal({ ladder: withPayload({ view_pct: 3 }), price: TICK });
    const card = panel("价格梯度图");
    expect(within(card).queryByText("大级别低点")).not.toBeInTheDocument();
    act(() => {
      services.priceStore.apply({ ...TICK, price: 86_000, ts_ms: TICK.ts_ms + 1000 });
    });
    expect(within(card).getByText("大级别低点")).toBeInTheDocument();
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
    expect(within(card).getByTestId("ladder-meta")).toHaveTextContent("69 条");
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
    expect(within(card).getByRole("group", { name: "类别开关" })).not.toHaveTextContent("参考价位");
  });
});

/** 说明里写了几天、几个的，和规则文件对一遍：规则改了而文字没改，这里会红。 */
function rules(relative: string): unknown {
  return JSON.parse(readFileSync(resolve(process.cwd(), "../services", relative), "utf8")) as unknown;
}

describe("终端页 · 价格梯度图 · 口径文字", () => {
  it("右列叫「参考价位」：扫过的、收回过的价位仍会列，不说「未发生」「尚未触及」", async () => {
    await renderTerminal();
    const card = panel("价格梯度图");
    expect(card.querySelector(".ladder__cols")).toHaveTextContent(/^已发生价位 · 距现价参考价位$/);
    expect(card).not.toHaveTextContent(/未发生|尚未触及/);
    expect(card).toHaveTextContent("右列是当前仍在参考的价位，其中只有裸 POC 与未命中的目标位是此后没再碰过的");
  });

  it("左列各类留多久写全，数字与规则文件一致", async () => {
    interface StructureRules {
      readonly pivots: { readonly show: number };
      readonly divergence: { readonly keep_h: number };
      readonly traps: { readonly track_h: number };
      readonly ladder: { readonly past_max_age_h: number };
    }
    const market = rules("market/src/market/rules/structure_v1.json") as StructureRules;
    const chain = rules("chain/src/chain/rules/chain_ladder_v1.json") as { readonly past_window_h: number };
    const hl = rules("chain/src/chain/rules/hl_calc_v1.json") as {
      readonly events: { readonly max_smart: number; readonly max_liq: number };
    };
    const liqEst = rules("chain/src/chain/rules/liq_est_v1.json") as { readonly swept: { readonly max_items: number } };
    await renderTerminal({ chain_ladder: blockFixture("chain_ladder") });
    const card = panel("价格梯度图");
    for (const text of [
      `破位与目标位留 ${market.ladder.past_max_age_h / 24} 天`,
      `拐点每级只列最近 ${market.pivots.show} 个`,
      `背离出结论后留 ${market.divergence.keep_h} 小时`,
      `套单进场满 ${market.traps.track_h} 小时后不再列`,
      `左列最多列近 ${chain.past_window_h} 小时`,
      // 条数先满的话覆盖不到 72 小时：聪明钱动向常常只有几小时。
      `聪明钱动向只有最近 ${hl.events.max_smart} 条`,
      `大户强平 ${hl.events.max_liq} 条`,
      `已扫的估算带 ${liqEst.swept.max_items} 条`,
    ]) {
      expect(card).toHaveTextContent(text);
    }
  });

  it("时间说明：拐点是确认时刻，HL 强平是发现时刻，其余才是发生时刻", async () => {
    await renderTerminal();
    expect(panel("价格梯度图")).toHaveTextContent(
      "已确认拐点的时间是确认时刻（极值本身更早），HL 大户强平是发现时刻（实际略早），其余为发生时刻",
    );
  });
});
