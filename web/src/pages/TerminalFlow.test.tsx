import { screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { parseEnvelope } from "../contract/index.ts";
import type { DerivativesBlock, FlowWindow } from "../contract/index.ts";
import { blockFixture, rawLegacyFixture } from "../test/fixtures.ts";
import { panel, renderTerminal } from "../test/terminal.tsx";

const derivatives = blockFixture("derivatives");

function withPayload(change: Partial<DerivativesBlock>) {
  return { derivatives: { ...derivatives, payload: { ...derivatives.payload, ...change } } };
}

describe("现货卡 · 同一时段现货对合约", () => {
  const table = () => within(panel("现货主动净买卖")).getByRole("table", { name: "同一时段：现货对合约" });
  const rows = () => within(table()).getAllByRole("row").slice(1);

  it("三个时段各一行：两边的净买入与一句话结论，写明只含币安", async () => {
    await renderTerminal();
    expect(rows()).toHaveLength(3);
    expect(rows()[0]).toHaveTextContent("近 1 小时");
    expect(rows()[0]).toHaveTextContent("+143");
    expect(rows()[0]).toHaveTextContent("+388");
    expect(rows()[0]).toHaveTextContent("两边都在买");
    expect(rows()[2]).toHaveTextContent("近 24 小时");
    expect(rows()[2]).toHaveTextContent("+1,427");
    expect(rows()[2]).toHaveTextContent("+3,205");
    expect(panel("现货主动净买卖")).toHaveTextContent("只算币安");
  });

  it("合约净量相对成交量很小：写差不多，不硬说方向", async () => {
    await renderTerminal();
    expect(rows()[1]).toHaveTextContent("−212");
    expect(rows()[1]).toHaveTextContent("只有现货在买");
  });

  it("两边反着来时标出来", async () => {
    const [first, ...rest] = derivatives.payload.flow_windows;
    const flow_windows: FlowWindow[] = [{ ...first!, spot_net_btc: -1_137, perp_net_btc: 4_533 }, ...rest];
    await renderTerminal(withPayload({ flow_windows }));
    expect(within(rows()[0]!).getByText("现货卖、合约买")).toHaveClass("ptag--hot");
  });

  it("某一边数据不够：写「积累中」，不当成 0，也不下结论", async () => {
    const flow_windows = derivatives.payload.flow_windows.map((row) => ({ ...row, perp_net_btc: null, perp_vol_btc: null }));
    await renderTerminal(withPayload({ flow_windows }));
    expect(within(rows()[0]!).getByText("积累中")).toBeInTheDocument();
    expect(rows()[0]).toHaveTextContent("+143");
    expect(rows()[0]).not.toHaveTextContent("两边");
  });

  /** 这一行两边都没有数。 */
  const emptied = (row: FlowWindow): FlowWindow => ({
    ...row,
    end_ms: null,
    spot_net_btc: null,
    spot_vol_btc: null,
    perp_net_btc: null,
    perp_vol_btc: null,
  });

  it("近 1 小时还没攒够、后两行有数：表头仍写截止时刻", async () => {
    const [first, ...rest] = derivatives.payload.flow_windows;
    await renderTerminal(withPayload({ flow_windows: [emptied(first!), ...rest] }));
    expect(within(panel("现货主动净买卖")).getByRole("columnheader", { name: /^截至 \d\d:\d\d$/ })).toBeInTheDocument();
    expect(rows()[0]).toHaveTextContent("积累中");
  });

  it("三行全空：不画表格，只说这一刻算不出；停更时不说成还在积累，也不许诺会恢复", async () => {
    await renderTerminal(withPayload({ flow_windows: derivatives.payload.flow_windows.map(emptied) }));
    const card = within(panel("现货主动净买卖"));
    const section = card.getByRole("heading", { name: "同一时段：现货对合约" }).parentElement!;
    expect(section).toHaveTextContent("币安现货或合约的分钟数据停更或还不够，这一刻算不出");
    expect(section).not.toHaveTextContent(/积累中|恢复|自动/);
    expect(card.queryByRole("table")).not.toBeInTheDocument();
  });

  it("旧快照没有这一项：整段不出现，其余内容照常", async () => {
    await renderTerminal({ derivatives: parseEnvelope("derivatives", rawLegacyFixture("derivatives-1.0")) });
    const card = panel("现货主动净买卖");
    expect(within(card).queryByRole("heading", { name: /同一时段/ })).not.toBeInTheDocument();
    expect(within(card).queryByRole("table")).not.toBeInTheDocument();
    expect(within(card).getByRole("region", { name: "币安 现货" })).toBeInTheDocument();
  });
});

describe("全所 OI · 合计行缺了哪家", () => {
  const total = () => within(panel("全所 OI")).getAllByRole("row")[1]!;

  it("合计行点名缺的场所，用提醒色；数字照给", async () => {
    await renderTerminal();
    expect(within(total()).getByText("缺 币安币本位")).toHaveClass("ptag--delayed");
    expect(total()).toHaveTextContent("204.2K");
  });

  it("不缺时没有标记", async () => {
    const oi = derivatives.payload.oi.map((row) => ({ ...row, missing_venues: [] }));
    await renderTerminal(withPayload({ oi }));
    expect(total()).not.toHaveTextContent("缺 ");
  });

  it("缺两家时都写出来", async () => {
    const oi = derivatives.payload.oi.map((row) =>
      row.venue === "total" ? { ...row, missing_venues: ["bybit" as const, "okx" as const] } : row,
    );
    await renderTerminal(withPayload({ oi }));
    expect(within(total()).getByText("缺 Bybit、OKX")).toBeInTheDocument();
  });
});

describe("旧快照的口径说明", () => {
  const old = () => parseEnvelope("derivatives", rawLegacyFixture("derivatives-1.0"));

  it("基差：那时只按标记价判断，不说「两种价格各算一遍」", async () => {
    await renderTerminal({ derivatives: old() });
    const card = panel("永续基差");
    expect(card).toHaveTextContent("只按标记价判断");
    expect(card).not.toHaveTextContent("取较低的一档");
  });

  it("OI 合计：那时缺一家就不合计，不说「缺了哪家会在行首标出」", async () => {
    await renderTerminal({ derivatives: old() });
    const card = panel("全所 OI");
    expect(card).toHaveTextContent("任一场所缺数据就不合计");
    expect(card).not.toHaveTextContent("缺了哪家会在行首标出");
  });
});

describe("永续基差 · 告警口径", () => {
  it("写明按标记价与最新价分别判断、取较低一档", async () => {
    await renderTerminal();
    const card = panel("永续基差");
    expect(card).toHaveTextContent("标记价与最新成交价各算一遍");
    expect(card).toHaveTextContent("取较低的一档");
    expect(screen.queryByText("页面显示出错了")).not.toBeInTheDocument();
  });
});
