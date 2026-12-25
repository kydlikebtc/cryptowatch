import { fireEvent, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { TagGroupSchema } from "../../../contract/index.ts";
import { fmtDateTime } from "../../../lib/format.ts";
import { blockFixture } from "../../../test/fixtures.ts";
import { FIXTURE_NOW_MS } from "../../../test/render.tsx";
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
    expect(card.getByText(/hl-profile-rules-v1.*hl-calc-rules-v2/)).toBeInTheDocument();
  });

  it("各群体给多空与净持仓，鲸单独一行且说明会重叠", async () => {
    await renderChain(<HlSmartFlowCard />);
    const table = within(screen.getByRole("table", { name: "各群体当前持仓" }));
    expect(table.getByRole("row", { name: /常盈利 46 .*−\$91\.6M/ })).toBeInTheDocument();
    expect(table.getByRole("row", { name: /^鲸 61/ })).toBeInTheDocument();
    expect(screen.getByText(/各行不能相加/)).toBeInTheDocument();
  });

  it("多空左右对照：各侧户数、均价、浮盈亏与浮盈户占比", async () => {
    await renderChain(<HlSmartFlowCard />);
    const table = within(screen.getByRole("table", { name: "各群体当前持仓" }));
    expect(table.getAllByRole("columnheader").map((cell) => cell.textContent)).toEqual([
      "群体",
      "户数",
      "多头",
      "空头",
      "净持仓",
    ]);
    const cells = within(table.getByRole("row", { name: /^常盈利/ })).getAllByRole("cell");
    expect(cells[1]).toHaveTextContent("$120.8M19 户 · 均价 93,820浮盈亏 +$4.4M · 84% 户浮盈");
    expect(cells[2]).toHaveTextContent("$212.3M27 户 · 均价 99,640浮盈亏 +$4.9M · 81% 户浮盈");
    expect(screen.getByText(/只统计已追踪的地址，不是全市场/)).toBeInTheDocument();
  });

  it("净变化把加减仓与追踪范围变化分开写", async () => {
    await renderChain(<HlSmartFlowCard />);
    const table = within(screen.getByRole("table", { name: "各群体净变化" }));
    const cells = within(table.getByRole("row", { name: /^普通/ })).getAllByRole("cell");
    expect(cells.map((cell) => cell.textContent)).toEqual(["+11837 户动过", "+6.2", "−343268 户动过", "+415"]);
  });

  it("某一侧没人持仓写「无持仓」；窗口算不出写「未知」", async () => {
    const [smart, ...rest] = payload.tags;
    const oneSided = {
      ...smart!,
      n: 27,
      long_usd_m: 0,
      long_n: 0,
      long_avg_px: null,
      long_upnl_usd_m: 0,
      long_win_pct: null,
      flow_24h: null,
    };
    await renderChain(<HlSmartFlowCard />, { hl_positions: hlEnvelope({ tags: [oneSided, ...rest] }) });
    const held = within(screen.getByRole("table", { name: "各群体当前持仓" }));
    expect(within(held.getByRole("row", { name: /^常盈利/ })).getAllByRole("cell")[1]).toHaveTextContent("$0无持仓");
    const flows = within(screen.getByRole("table", { name: "各群体净变化" }));
    const cells = within(flows.getByRole("row", { name: /^常盈利/ })).getAllByRole("cell");
    expect(cells.map((cell) => cell.textContent)).toEqual(["−1431 户动过", "0.0", "未知"]);
  });

  it("旧快照没有两侧明细与净变化：写「—」与「未知」，不写 0", async () => {
    const tags = payload.tags.map((tag) =>
      TagGroupSchema.parse({ tag: tag.tag, n: tag.n, long_usd_m: tag.long_usd_m, short_usd_m: tag.short_usd_m }),
    );
    await renderChain(<HlSmartFlowCard />, { hl_positions: hlEnvelope({ tags }) });
    const held = within(screen.getByRole("table", { name: "各群体当前持仓" }));
    expect(within(held.getByRole("row", { name: /^常盈利/ })).getAllByRole("cell")[1]).toHaveTextContent(
      "$120.8M— 户 · 均价 —浮盈亏 — · 浮盈户 —",
    );
    expect(screen.getAllByText("未知")).toHaveLength(10);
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

  it("同一地址连着几笔只核对最后一笔：前面的写「未查」，悬停说明原因", async () => {
    const event = payload.smart_events[1]!;
    const skipped = { ...event, confirmed: true, liq_px: null, entry_px: null, leverage: null };
    await renderChain(<HlSmartFlowCard />, { hl_positions: hlEnvelope({ smart_events: [skipped] }) });
    const item = within(screen.getByTestId("smart-event"));
    const cells = item.getAllByText("未查");
    expect(cells).toHaveLength(3);
    for (const cell of cells) {
      expect(cell.closest("[title]")).toHaveAttribute("title", "同一地址连着几笔时只核对最后一笔，这一笔没有单独查");
    }
    expect(item.getByText("动作后仓位").closest("div")).toHaveAttribute("title", "没有单独查，按成交推算");
    expect(item.queryByText("接口未给")).toBeNull();
  });

  it("写明只列最近几条、最早一条在多久前；没有动向就不写", async () => {
    const view = await renderChain(<HlSmartFlowCard />);
    expect(screen.getByText(new RegExp(`^最近 ${payload.smart_events.length} 条，最早一条在 .+前$`))).toBeInTheDocument();
    view.unmount();
    await renderChain(<HlSmartFlowCard />, { hl_positions: hlEnvelope({ smart_events: [] }) });
    expect(screen.queryByText(/最早一条/)).toBeNull();
  });

  it.each([
    [117, "1 小时 57 分前"],
    [12, "12 分钟前"],
    [0, "不足 1 分钟前"],
  ] as const)("最早一条在 %i 分钟前：写到分钟，不把将近两小时写成 1 小时", async (minutes, text) => {
    const [first] = payload.smart_events;
    const at = (id: string, ago: number) => ({ ...first!, id, ts_ms: FIXTURE_NOW_MS - ago * 60_000 });
    const smart_events = [at("new", 0), at("old", minutes)];
    await renderChain(<HlSmartFlowCard />, { hl_positions: hlEnvelope({ smart_events }) });
    expect(screen.getByText(`最近 2 条，最早一条在 ${text}`)).toBeInTheDocument();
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

  it("时间是发现时刻：悬停与说明都写明实际更早", async () => {
    await renderChain(<HlLiqEventsCard />);
    const [event] = payload.liq_events;
    const time = screen.getAllByTestId("hl-liq-event")[0]!.querySelector("time");
    expect(time).toHaveAttribute("title", `发现于 ${fmtDateTime(event!.ts_ms)}，实际强平更早`);
    expect(panel("HL 大户强平 · 实测")).toHaveTextContent(
      "时间是发现时刻：平时比实际晚几秒到十几分钟，服务休眠或断线之后可能晚几小时",
    );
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
