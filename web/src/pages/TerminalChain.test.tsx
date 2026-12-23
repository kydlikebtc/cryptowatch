import { screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { blockFixture } from "../test/fixtures.ts";
import { panel, renderTerminal } from "../test/terminal.tsx";

function kpi(name: string): HTMLElement {
  return within(screen.getByRole("region", { name: "关键指标" })).getByRole("group", { name });
}

describe("终端页 · 链上区块", () => {
  it("全景图与链上卡组都在页面上，各自读到了自己的块", async () => {
    await renderTerminal();
    expect(panel("主战区全景图")).not.toHaveTextContent("暂无数据");
    const chain = screen.getByRole("region", { name: "链上持仓" });
    expect(within(chain).getByRole("group", { name: "Hyperliquid 持仓层" })).toBeInTheDocument();
    expect(within(chain).getByRole("group", { name: "交易所估算层" })).toBeInTheDocument();
    expect(chain).not.toHaveTextContent("暂无数据");
  });

  it("链上服务一个块都没推过：链上部分各自说明，行情侧的卡片照常", async () => {
    const none = { hl_positions: null, cex_positions: null, liq_est: null, panorama: null } as const;
    await renderTerminal({ ...none, chain_ladder: null, chain_sentinels: null });
    expect(within(panel("主战区全景图")).getByText("暂无数据")).toBeInTheDocument();
    expect(within(panel("价格梯度图")).getAllByTestId("ladder-bucket").length).toBeGreaterThan(5);
    expect(within(panel("哨兵")).getAllByTestId("sentinel-item").length).toBeGreaterThan(0);
    expect(within(panel("资金费率")).getAllByRole("row")).toHaveLength(5);
  });

  it("HL 清算磁力是真实数据：偏向、两侧待清算额、覆盖率；不受行情块缺失影响", async () => {
    const magnet = blockFixture("hl_positions").payload.liq_map!.magnet!;
    const first = await renderTerminal({ market: null });
    const cell = kpi("HL 清算磁力");
    expect(cell).toHaveTextContent(Math.abs(magnet.bias).toFixed(2));
    expect(cell).toHaveTextContent(/上方 \$[\d.]+M.*下方 \$[\d.]+M.*覆盖率 [\d.]+%/);
    expect(cell).not.toHaveTextContent("规划中");
    first.unmount();

    await renderTerminal({ hl_positions: null });
    expect(kpi("HL 清算磁力")).toHaveTextContent("暂无数据");
    expect(kpi("HL 清算磁力")).not.toHaveTextContent("$0");
  });
});
