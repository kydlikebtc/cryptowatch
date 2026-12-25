import { screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import type { EnvelopeByBlock, OiRow } from "../../contract/index.ts";
import { blockFixture } from "../../test/fixtures.ts";
import { fakeServices, renderWithApp } from "../../test/render.tsx";
import { OiCard } from "./OiCard.tsx";
import { venueName } from "./venues.ts";

const envelope = blockFixture("derivatives");
const FLOW = { open_long: 0, close_long: 0, open_short: 120, close_short: 40, unknown: 0 } as const;

function withRow(venue: OiRow["venue"], change: Partial<OiRow>): EnvelopeByBlock["derivatives"] {
  const oi = envelope.payload.oi.map((row) => (row.venue === venue ? { ...row, ...change } : row));
  return { ...envelope, payload: { ...envelope.payload, oi } };
}

async function renderCard(derivatives: EnvelopeByBlock["derivatives"]): Promise<void> {
  const services = fakeServices({ derivatives });
  await services.blockStore.refresh("derivatives");
  renderWithApp(<OiCard />, { services });
}

function row(venue: OiRow["venue"]): HTMLElement {
  return screen.getByRole("row", { name: new RegExp(`^${venueName(venue)}`) });
}

describe("全所 OI 卡 · 24h 归因", () => {
  it("币本位有归因时画出归因条", async () => {
    await renderCard(withRow("binance_coinm", { flow_24h: FLOW, verdict: "开空为主" }));
    const coinm = row("binance_coinm");
    expect(within(coinm).getByRole("img")).toHaveAccessibleName(/开空 120/);
    expect(coinm).toHaveTextContent("开空为主");
  });

  it("币本位归因为空是可归因的小时不够，不是没有成交流", async () => {
    await renderCard(withRow("binance_coinm", { flow_24h: null, verdict: null }));
    expect(row("binance_coinm")).toHaveTextContent("积累中");
    expect(row("binance_coinm")).not.toHaveTextContent("无成交流");
    const flow = row("binance_coinm").querySelector<HTMLElement>(".oi__flow")!;
    expect(within(flow).getByText("积累中")).toHaveAttribute(
      "title",
      "近 24 个整点小时里，持仓与买卖量都有数的不到 20 个，先不归因",
    );
  });

  it("Hyperliquid 没有成交流", async () => {
    await renderCard(withRow("hyperliquid", { flow_24h: null, verdict: null }));
    expect(row("hyperliquid")).toHaveTextContent("无成交流");
  });

  it("说明写清 OKX 小时值与币本位按张数的口径", async () => {
    await renderCard(envelope);
    const note = screen.getByText(/持仓量统一为单边口径/);
    expect(note).toHaveTextContent("Hyperliquid 暂无成交流");
    expect(note).toHaveTextContent("归因只到上一个整点");
    expect(note).toHaveTextContent("价格没动、或 CVD 与价格反向的小时记为不明");
    expect(note).toHaveTextContent("OKX 某小时的逐分钟买卖量不全时，改用交易所公布的小时值");
    expect(note).toHaveTextContent("币本位按张数的变化算");
    expect(note).not.toHaveTextContent("币本位与 Hyperliquid 暂无成交流");
  });
});
