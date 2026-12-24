import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { blockFixture } from "../../../test/fixtures.ts";
import { panel, renderTerminal } from "../../../test/terminal.tsx";
import { mergeLadders } from "./mergeLadder.ts";

const market = blockFixture("ladder");
const chain = blockFixture("chain_ladder");
const KEY = "cd.ladder.v1";

const card = () => panel("价格梯度图");
const button = (name: string) => within(card()).getByRole("button", { name });
const category = (name: RegExp) =>
  within(within(card()).getByRole("group", { name: "类别开关" })).getByRole("button", { name });

describe("梯度图 · 记住筛选", () => {
  it("关掉的类别与「显示全部」在重新打开页面后还在，并写明隐藏了几类", async () => {
    const user = userEvent.setup();
    const first = await renderTerminal();
    await user.click(category(/现货挂单墙/));
    await user.click(category(/已确认拐点/));
    await user.click(button("显示全部"));
    first.unmount();

    await renderTerminal();
    expect(category(/现货挂单墙/)).toHaveAttribute("aria-pressed", "false");
    expect(button("显示全部")).toHaveAttribute("aria-pressed", "true");
    expect(card()).toHaveTextContent("已隐藏 2 类");
  });

  it("一键恢复全部类别；没有隐藏时不出现这一项", async () => {
    const user = userEvent.setup();
    await renderTerminal();
    expect(within(card()).queryByText(/已隐藏/)).not.toBeInTheDocument();
    await user.click(category(/现货挂单墙/));
    await user.click(button("恢复"));
    expect(category(/现货挂单墙/)).toHaveAttribute("aria-pressed", "true");
    expect(within(card()).queryByText(/已隐藏/)).not.toBeInTheDocument();
    expect(window.localStorage.getItem(KEY)).toBe(JSON.stringify({ off: [], showAll: false }));
  });

  it("存下的类别这会儿不在图里（那一侧没有数据）：不算进「已隐藏」，等它回来仍然隐藏", async () => {
    window.localStorage.setItem(KEY, JSON.stringify({ off: ["hl_liq"], showAll: false }));
    const without = await renderTerminal({ chain_ladder: null });
    expect(within(card()).queryByText(/已隐藏/)).not.toBeInTheDocument();
    without.unmount();
    await renderTerminal();
    expect(card()).toHaveTextContent("已隐藏 1 类");
  });

  it("存下的内容坏了就用默认值，不影响打开", async () => {
    window.localStorage.setItem(KEY, '{"off":"全部"}');
    await renderTerminal();
    expect(category(/现货挂单墙/)).toHaveAttribute("aria-pressed", "true");
    expect(screen.queryByText("这张卡显示出错了")).not.toBeInTheDocument();
  });
});

describe("梯度图 · 小字写规则版本", () => {
  it("两侧的规则版本都写出来，行情侧在前", async () => {
    await renderTerminal();
    expect(card()).toHaveTextContent(
      `条目优先级为自定基线（${market.payload.rule_version}、${chain.payload.rule_version}）。`,
    );
  });

  it("只有一侧时只写那一侧的", async () => {
    await renderTerminal({ ladder: null });
    expect(card()).toHaveTextContent(`条目优先级为自定基线（${chain.payload.rule_version}）。`);
  });

  it("旧快照没有版本：不留空括号", async () => {
    const strip = <T extends { payload: object }>(envelope: T): T => ({
      ...envelope,
      payload: { ...envelope.payload, rule_version: null },
    });
    await renderTerminal({ ladder: strip(market), chain_ladder: strip(chain) });
    expect(card()).toHaveTextContent("条目优先级为自定基线。");
  });

  it("合并结果里按「行情侧、链上侧」给出，缺的跳过", () => {
    expect(mergeLadders(market.payload, chain.payload)?.ruleVersions).toEqual([
      market.payload.rule_version,
      chain.payload.rule_version,
    ]);
    const unknown = { ...market.payload, rule_version: null };
    expect(mergeLadders(unknown, chain.payload)?.ruleVersions).toEqual([chain.payload.rule_version]);
    expect(mergeLadders(unknown, null)?.ruleVersions).toEqual([]);
  });
});
