import { screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import type { EnvelopeByBlock, SpotRow } from "../../contract/index.ts";
import { blockFixture } from "../../test/fixtures.ts";
import { fakeServices, renderWithApp } from "../../test/render.tsx";
import { SpotCard } from "./SpotCard.tsx";

const envelope = blockFixture("derivatives");

function withRow(venue: SpotRow["venue"], change: Partial<SpotRow>): EnvelopeByBlock["derivatives"] {
  const spot = envelope.payload.spot.map((row) => (row.venue === venue ? { ...row, ...change } : row));
  return { ...envelope, payload: { ...envelope.payload, spot } };
}

async function renderCard(derivatives: EnvelopeByBlock["derivatives"]): Promise<void> {
  const services = fakeServices({ derivatives });
  await services.blockStore.refresh("derivatives");
  renderWithApp(<SpotCard />, { services });
}

function venue(name: string): HTMLElement {
  return screen.getByRole("region", { name: `${name} 现货` });
}

/** 一项指标：指标名与数值所在的那一格。 */
function stat(region: HTMLElement, label: string): HTMLElement | null {
  return within(region).getByText(label).closest("dt")?.parentElement ?? null;
}

const WALL = { side: "ask", price: 97_500, btc: 120, usd_m: 11.7, persistence: "stable" } as const;

describe("现货卡 · 挂单墙范围", () => {
  it("写明本次实际看到现价上下多少", async () => {
    await renderCard(withRow("binance", { walls: [WALL], wall_covered_pct: 2.56 }));
    expect(within(venue("币安")).getByRole("heading", { name: /挂单墙/ })).toHaveTextContent("挂单墙 本次只看到 ±2.56%");
  });

  it("旧快照有挂单墙但没有范围：写范围未知，不编数字", async () => {
    await renderCard(withRow("binance", { walls: [WALL], wall_covered_pct: null }));
    const heading = within(venue("币安")).getByRole("heading", { name: /挂单墙/ });
    expect(heading).toHaveTextContent("挂单墙 范围未知");
    expect(heading).not.toHaveTextContent("±");
  });

  it("没取到订单簿：只留占位，不提范围", async () => {
    await renderCard(withRow("coinbase", { walls: [], wall_covered_pct: null }));
    expect(within(venue("Coinbase")).getByRole("heading", { name: /挂单墙/ })).toHaveTextContent(/^挂单墙$/);
  });

  it("看过订单簿但范围内没有墙：照样写看了多宽", async () => {
    await renderCard(withRow("coinbase", { walls: [], wall_covered_pct: 3 }));
    expect(within(venue("Coinbase")).getByRole("heading", { name: /挂单墙/ })).toHaveTextContent("本次只看到 ±3.00%");
  });
});

describe("现货卡 · Coinbase 买卖量", () => {
  it("有值就显示；还没补齐时显示积累中", async () => {
    await renderCard(withRow("coinbase", { net_24h_btc: 321, base_7d_btc: null }));
    const coinbase = venue("Coinbase");
    expect(stat(coinbase, "24h 净买入")).toHaveTextContent("+321");
    expect(stat(coinbase, "7 日基线")).toHaveTextContent("积累中");
  });

  it("说明里写断线会补回，不再说历史不可回补", async () => {
    await renderCard(envelope);
    expect(screen.getByText(/断线缺的分钟会用公开逐笔成交补回/)).toBeInTheDocument();
    expect(screen.queryByText(/不可回补/)).not.toBeInTheDocument();
  });
});

describe("现货卡 · 说明与算法一致", () => {
  it("挂单墙是买卖两侧各前三；「持续」的门槛是上一轮不少于本轮的一成", async () => {
    await renderCard(withRow("binance", { walls: [WALL], wall_covered_pct: 2.56 }));
    const note = screen.getByText(/单位 BTC。净买入/);
    expect(note).toHaveTextContent("买卖两侧各取前三");
    expect(note).toHaveTextContent("上一轮订单簿同一价位的挂单不少于本轮的一成");
    expect(within(venue("币安")).getByText("持续")).toHaveAttribute("title", "上一轮同一价位的挂单不少于本轮的一成");
  });

  it("基线是平均每小时净量乘 24，不是几个完整窗口的平均", async () => {
    await renderCard(envelope);
    for (const days of [7, 30]) {
      expect(stat(venue("币安"), `${days} 日基线`)).toHaveAttribute(
        "title",
        `近 ${days} 天里数据完整的小时，平均每小时净量 × 24`,
      );
    }
  });
});
