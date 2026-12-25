import { screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import type { BatchItem, VenueBatches } from "../../../contract/index.ts";
import { fmtDateTime } from "../../../lib/format.ts";
import { blockFixture } from "../../../test/fixtures.ts";
import { panel } from "../../../test/terminal.tsx";
import { cexEnvelope, renderChain } from "../testSupport.ts";
import { CexBatchesCard } from "./CexBatchesCard.tsx";
import { CexTiltCard } from "./CexTiltCard.tsx";

const payload = blockFixture("cex_positions").payload;
const OKX_OFF = { id: "venue_disabled:okx", title: "OKX", reason: "该场所已在配置里停用" };

function venuePatch(patch: Partial<VenueBatches>): VenueBatches[] {
  return payload.batches.map((venue) => (venue.venue === "binance" ? { ...venue, ...patch } : venue));
}

function onlyItem(patch: Partial<BatchItem>): VenueBatches[] {
  return venuePatch({ items: [{ ...payload.batches[0]!.items[0]!, ...patch }] });
}

describe("CexBatchesCard", () => {
  it("虚线外框加「估算」标签，规模写「不少于」，带规则版本", async () => {
    await renderChain(<CexBatchesCard />);
    const card = panel("CEX 估算批次");
    expect(card).toHaveClass("panel--est");
    expect(within(card).getByTestId("evidence")).toHaveTextContent(/^估算.*不是逐户持仓/);
    const items = within(screen.getByRole("group", { name: /^币安/ })).getAllByTestId("cex-batch");
    expect(items).toHaveLength(payload.batches[0]!.items.length);
    expect(items[0]).toHaveTextContent("不少于 3,120 BTC");
    expect(items[0]).toHaveTextContent("≥ $306.7M");
    expect(items[0]).toHaveTextContent("浮亏减仓");
    expect(within(card).getByText(/cex-rules-v3/)).toBeInTheDocument();
  });

  it("留存条一律画斜纹，和实测的实心条区分开", async () => {
    await renderChain(<CexBatchesCard />);
    for (const bar of screen.getAllByRole("img", { name: /^估算留存/ })) {
      expect(bar.querySelector(".cbar__fill")?.getAttribute("fill")).toMatch(/^url\(#/);
    }
  });

  it("积累中的场所写有效小时数，不显示空批次列表", async () => {
    await renderChain(<CexBatchesCard />);
    const okx = screen.getByRole("group", { name: /^OKX/ });
    expect(okx).toHaveTextContent("积累中");
    expect(okx).toHaveTextContent("已有 218 个有效小时");
    expect(within(okx).queryByTestId("cex-batch")).toBeNull();
  });

  it("停用的场所写原因", async () => {
    const batches = payload.batches.map((v) => (v.venue === "okx" ? { ...v, state: "disabled" as const } : v));
    await renderChain(<CexBatchesCard />, {
      cex_positions: cexEnvelope({ batches, unavailable: [...payload.unavailable, OKX_OFF] }),
    });
    const okx = screen.getByRole("group", { name: /^OKX/ });
    expect(okx).toHaveTextContent("已停用");
    expect(okx).toHaveTextContent("该场所已在配置里停用");
  });

  it("说明与算法一致：在场只记方向明确的小时，对不上的减仓不冲减，每所只列最大的几个", async () => {
    await renderChain(<CexBatchesCard />);
    const card = panel("CEX 估算批次");
    expect(card).toHaveTextContent("涨跌与主动买卖量对不上的减仓小时不冲减");
    expect(card).toHaveTextContent("每所只单独列出规模最大的几个");
    expect(card.querySelector(".cvenue__lots")).toHaveAttribute("title", expect.stringContaining("每个方向明确的增仓小时"));
  });

  it("方向不明的批次不给盈亏与留存，写「—」", async () => {
    await renderChain(<CexBatchesCard />);
    const unknown = screen.getAllByTestId("cex-batch").find((item) => item.textContent.includes("方向不明"))!;
    expect(within(unknown).getAllByText("—")).toHaveLength(2);
    expect(within(unknown).getByText("?")).toBeInTheDocument();
  });

  it("已出清写原因；留存按 OI 退化时注明；没有批次时说明", async () => {
    const view = await renderChain(<CexBatchesCard />, {
      cex_positions: cexEnvelope({
        batches: onlyItem({ retained_method: "net_oi", cleared_reason: "stop", status: "cleared", status_label: "已出清" }),
      }),
    });
    const item = within(screen.getByRole("group", { name: /^币安/ })).getByTestId("cex-batch");
    expect(item).toHaveTextContent("按 OI 净变化");
    expect(within(item).getByText("按 OI 净变化")).toHaveAttribute(
      "title",
      "方向不明，或减仓时缺主动买卖量：按之后的 OI 净变化估算，偏粗",
    );
    expect(item).toHaveTextContent("止损离场");
    view.unmount();
    await renderChain(<CexBatchesCard />, { cex_positions: cexEnvelope({ batches: venuePatch({ items: [] }) }) });
    expect(screen.getByRole("group", { name: /^币安/ })).toHaveTextContent("近期没有显著批次");
  });
});

describe("CexBatchesCard · 数据断更", () => {
  const STALE = { id: "venue_stale:binance", title: "币安 数据断更", reason: "数据停在 3 小时前" };

  it("在场汇总给不出来时说明原因，标「断更」，历史批次照列", async () => {
    await renderChain(<CexBatchesCard />, {
      cex_positions: cexEnvelope({ batches: venuePatch({ lots: null }), unavailable: [...payload.unavailable, STALE] }),
    });
    const venue = screen.getByRole("group", { name: /^币安/ });
    expect(venue).toHaveTextContent("数据断更");
    expect(venue).toHaveTextContent("数据停在 3 小时前");
    expect(within(venue).getAllByTestId("cex-batch").length).toBeGreaterThan(0);
  });

  it("未接入清单里断更与未接入分开标", async () => {
    await renderChain(<CexTiltCard />, { cex_positions: cexEnvelope({ unavailable: [...payload.unavailable, STALE] }) });
    expect(screen.getByTestId("unavailable-venue_stale:binance")).toHaveTextContent("断更");
    expect(screen.getByTestId("unavailable-venue_stale:binance")).not.toHaveTextContent("未接入");
  });
});

describe("CexTiltCard", () => {
  it("标「比例统计」，七行都在，口径名区分大户与精英", async () => {
    await renderChain(<CexTiltCard />);
    const card = panel("大户倾向 · 比例");
    expect(card).toHaveClass("panel--est");
    expect(within(card).getByTestId("evidence")).toHaveTextContent(/^比例统计.*不是逐户实测/);
    const rows = screen.getAllByTestId("tilt-row");
    expect(rows).toHaveLength(7);
    expect(rows[0]).toHaveTextContent("大户 · 持仓量");
    expect(rows[3]).toHaveTextContent("精英 · 持仓量");
    expect(within(card).getByText(/前 5% 的用户/)).toBeInTheDocument();
    expect(within(card).getByText(/cex-rules-v3/)).toBeInTheDocument();
    expect(screen.getByTestId("unavailable-cex_account_level")).toHaveTextContent("未接入");
  });

  it("给共识与两所的 z 值、门槛", async () => {
    await renderChain(<CexTiltCard />);
    const consensus = screen.getByTestId("tilt-consensus");
    expect(consensus).toHaveTextContent("两所大户同步偏多");
    expect(consensus).toHaveTextContent("+1.36");
    expect(consensus).toHaveTextContent("±1");
  });

  it("历史不够时分位与 z 写「积累中」，共识写「暂不判断」", async () => {
    const rows = payload.tilt.rows.map((row) => (row.venue === "okx" ? { ...row, pctl: null, z: null } : row));
    const consensus = { ...payload.tilt.consensus, label: null, z_okx: null };
    await renderChain(<CexTiltCard />, { cex_positions: cexEnvelope({ tilt: { ...payload.tilt, rows, consensus } }) });
    expect(within(screen.getAllByTestId("tilt-row")[3]!).getAllByText("积累中")).toHaveLength(2);
    expect(screen.getByTestId("tilt-consensus")).toHaveTextContent("暂不判断");
    expect(screen.getByTestId("tilt-consensus")).toHaveTextContent("OKX 缺");
  });

  it("某行断更时标出数据停在几点并压暗，不写「积累中」，也不当成当前值", async () => {
    const at = payload.as_of_ms - 20 * 3_600_000;
    const rows = payload.tilt.rows.map((row, i) => (i === 3 ? { ...row, as_of_ms: at, pctl: null, z: null } : row));
    const consensus = { ...payload.tilt.consensus, label: null, z_okx: null };
    await renderChain(<CexTiltCard />, { cex_positions: cexEnvelope({ tilt: { ...payload.tilt, rows, consensus } }) });
    const [fresh, , , stale] = screen.getAllByTestId("tilt-row");
    expect(stale).toHaveTextContent(`数据停在 ${fmtDateTime(at)}`);
    expect(stale).toHaveClass("ctilt__off");
    expect(stale).not.toHaveTextContent("积累中");
    expect(fresh).not.toHaveTextContent("数据停在");
    expect(fresh).not.toHaveClass("ctilt__off");
    expect(screen.getByTestId("tilt-consensus")).toHaveTextContent("数据断更");
  });

  it("场所停用时整行写「—」并标「已停用」，不写「积累中」", async () => {
    const off = { long_share_pct: null, d1h: null, d24h: null, pctl: null, z: null, as_of_ms: null };
    const tilt = {
      ...payload.tilt,
      rows: payload.tilt.rows.map((row) => (row.venue === "okx" ? { ...row, ...off } : row)),
      derived: payload.tilt.derived.map((row) =>
        row.venue === "okx" ? { ...row, size_ratio: null, divergence_pp: null, net_long_index: null } : row,
      ),
    };
    await renderChain(<CexTiltCard />, {
      cex_positions: cexEnvelope({ tilt, unavailable: [...payload.unavailable, OKX_OFF] }),
    });
    const row = screen.getAllByTestId("tilt-row")[3]!;
    expect(row).toHaveTextContent("已停用");
    expect(within(row).getAllByText("—")).toHaveLength(5);
    expect(row).not.toHaveTextContent("积累中");
    expect(screen.getByTestId("unavailable-venue_disabled:okx")).toHaveTextContent("已停用");
  });
});
