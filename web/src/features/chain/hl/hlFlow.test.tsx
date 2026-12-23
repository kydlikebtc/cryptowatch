import { fireEvent, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { blockFixture } from "../../../test/fixtures.ts";
import { panel } from "../../../test/terminal.tsx";
import { censusEnvelope, hlEnvelope, renderChain } from "../testSupport.ts";
import { HlLiqEventsCard } from "./HlLiqEventsCard.tsx";
import { HlSmartFlowCard } from "./HlSmartFlowCard.tsx";

const payload = blockFixture("hl_positions").payload;

describe("HlSmartFlowCard", () => {
  it("标「实验规则」并写出两套规则版本", async () => {
    await renderChain(<HlSmartFlowCard />);
    const card = within(panel("HL 聪明钱动向 · 实测"));
    expect(card.getByText("实验规则")).toBeInTheDocument();
    expect(card.getByText(/hl-profile-rules-v1.*hl-calc-rules-v1/)).toBeInTheDocument();
  });

  it("各群体给多空与净持仓，鲸单独一行且说明会重叠", async () => {
    await renderChain(<HlSmartFlowCard />);
    const table = within(screen.getByRole("table", { name: "各群体当前持仓" }));
    expect(table.getByRole("row", { name: /常盈利 46 .*−\$91\.6M/ })).toBeInTheDocument();
    expect(table.getByRole("row", { name: /^鲸 61/ })).toBeInTheDocument();
    expect(screen.getByText(/各行不能相加/)).toBeInTheDocument();
  });

  it("没核对的动作标「待核对」，空字段写「待确认」", async () => {
    await renderChain(<HlSmartFlowCard />);
    const first = screen.getAllByTestId("smart-event")[0]!;
    expect(first).toHaveTextContent("加多");
    expect(first).toHaveTextContent("待核对");
    expect(within(first).getAllByText("待确认")).toHaveLength(3);
    expect(first).toHaveTextContent("0xedde…a387");
    expect(first).toHaveTextContent("3 回合 · 胜率 67%");
  });

  it("画像没完成的写「画像中」，平仓后的写「已平完」而不是 0", async () => {
    await renderChain(<HlSmartFlowCard />);
    const events = screen.getAllByTestId("smart-event");
    const pending = events.find((item) => item.textContent.includes("减空"))!;
    expect(within(pending).getAllByText("画像中")).toHaveLength(2);
    expect(pending).toHaveTextContent("此前没有记录到动作");
    const closed = events.find((item) => item.textContent.includes("已平完"))!;
    expect(closed).toHaveTextContent("平多");
    expect(within(closed).getAllByText("—")).toHaveLength(3);
  });

  it("条目多时可以展开，普查阶段事件照给", async () => {
    await renderChain(<HlSmartFlowCard />, { hl_positions: censusEnvelope() });
    expect(screen.getAllByTestId("smart-event")).toHaveLength(6);
    fireEvent.click(screen.getByRole("button", { name: "显示全部 7 条动向" }));
    expect(screen.getAllByTestId("smart-event")).toHaveLength(7);
  });

  it("没有事件时写明", async () => {
    await renderChain(<HlSmartFlowCard />, { hl_positions: hlEnvelope({ smart_events: [] }) });
    expect(screen.getByText("近期没有带标签地址或鲸的大额动作")).toBeInTheDocument();
  });
});

describe("HlLiqEventsCard", () => {
  it("列出方向、金额、方式与账户损伤，并说明不是全市场", async () => {
    await renderChain(<HlLiqEventsCard />);
    const [first] = screen.getAllByTestId("hl-liq-event");
    expect(first).toHaveTextContent("空头被强平");
    expect(first).toHaveTextContent("$2.1M");
    expect(first).toHaveTextContent("市价强平");
    expect(first).toHaveTextContent("83%");
    expect(screen.getByTestId("evidence")).toHaveTextContent("不是全市场强平");
  });

  it("方式、盈亏、账户占比缺失时写「—」", async () => {
    const [event] = payload.liq_events;
    await renderChain(<HlLiqEventsCard />, {
      hl_positions: hlEnvelope({
        liq_events: [{ ...event!, method: null, closed_pnl_usd: null, damage_pct: null, prev_account_value_usd: null }],
      }),
    });
    expect(within(screen.getByTestId("hl-liq-event")).getAllByText("—")).toHaveLength(3);
  });

  it("超过 5 条时折叠；没有时写明", async () => {
    const [event] = payload.liq_events;
    const many = Array.from({ length: 8 }, (_, i) => ({ ...event!, id: `${event!.addr_id}:${i}` }));
    const view = await renderChain(<HlLiqEventsCard />, { hl_positions: hlEnvelope({ liq_events: many }) });
    expect(screen.getAllByTestId("hl-liq-event")).toHaveLength(5);
    fireEvent.click(screen.getByRole("button", { name: "显示全部 8 条强平" }));
    expect(screen.getAllByTestId("hl-liq-event")).toHaveLength(8);
    view.unmount();
    await renderChain(<HlLiqEventsCard />, { hl_positions: hlEnvelope({ liq_events: [] }) });
    expect(screen.getByText("近期没有已确认的大户强平")).toBeInTheDocument();
  });
});
