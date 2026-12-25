import { act, screen, within } from "@testing-library/react";
import { beforeEach, describe, expect, it } from "vitest";

import { setLogSink } from "../../lib/logger.ts";
import type { LogEntry } from "../../lib/logger.ts";
import { blockFixture } from "../../test/fixtures.ts";
import { ChainSection } from "./index.ts";
import { censusEnvelope, hlEnvelope, liqEstEnvelope, renderChain } from "./testSupport.ts";

const GENERATED = blockFixture("hl_positions").generated_ms;
const MEASURED = ["HL 持仓覆盖率 · 实测", "HL 清算地图 · 实测", "HL 盈亏四象限 · 实测", "HL 成本带 · 实测", "HL 聪明钱动向 · 实测", "HL 大户强平 · 实测"];
const ESTIMATED = ["CEX 估算批次", "大户倾向 · 比例", "清算估算带 · 模型"];

const group = (name: string): HTMLElement => screen.getByRole("group", { name });

describe("ChainSection 版面", () => {
  it("实测与推算分成两组：外框、标签、标题都不同", async () => {
    await renderChain(<ChainSection />);
    const measured = within(group("Hyperliquid 持仓层"));
    const estimated = within(group("交易所估算层"));
    for (const name of MEASURED) {
      const card = measured.getByRole("region", { name });
      expect(card).not.toHaveClass("panel--est");
      expect(card.querySelector(".evid__tag")).toHaveTextContent(/^实测$/);
    }
    for (const name of ESTIMATED) {
      const card = estimated.getByRole("region", { name });
      expect(card).toHaveClass("panel--est");
      expect(card.querySelector(".evid__tag")).toHaveTextContent(/^(估算|比例统计|模型)$/);
      expect(card).toHaveTextContent(/不是(逐户|真实)/);
    }
  });

  it("实测卡里的条形是实心，不出现斜纹", async () => {
    await renderChain(<ChainSection />);
    expect(group("Hyperliquid 持仓层").querySelector("pattern")).toBeNull();
    expect(group("交易所估算层").querySelector("pattern")).not.toBeNull();
  });

  it("每张卡的口径小字都带规则版本", async () => {
    await renderChain(<ChainSection />);
    for (const name of [...MEASURED, ...ESTIMATED]) {
      expect(screen.getByRole("region", { name })).toHaveTextContent(/-rules-v\d+/);
    }
  });

  it("页面里不出现完整地址", async () => {
    const { container } = await renderChain(<ChainSection />);
    expect(container.innerHTML).not.toMatch(/0x[0-9a-fA-F]{40}/);
  });

  it("有署名要求时显示署名，没有时不占位", async () => {
    const view = await renderChain(<ChainSection />);
    expect(screen.queryByTestId("chain-attributions")).toBeNull();
    view.unmount();
    await renderChain(<ChainSection />, { hl_positions: hlEnvelope({ attributions: ["示例数据集（CC BY 4.0）"] }) });
    expect(screen.getByTestId("chain-attributions")).toHaveTextContent("示例数据集（CC BY 4.0）");
  });
});

describe("ChainSection 数据状态", () => {
  it("普查阶段：三张图写原因，动向照给", async () => {
    await renderChain(<ChainSection />, { hl_positions: censusEnvelope() });
    expect(within(group("Hyperliquid 持仓层")).getAllByRole("note")).toHaveLength(3);
    expect(screen.getAllByTestId("smart-event").length).toBeGreaterThan(0);
  });

  it("HL 块还没有数据时只留覆盖率卡说明，估算层不受影响", async () => {
    await renderChain(<ChainSection />, { hl_positions: null });
    const cards = within(group("Hyperliquid 持仓层")).getAllByRole("region");
    expect(cards).toHaveLength(1);
    expect(cards[0]).toHaveTextContent("暂无数据");
    expect(screen.getAllByTestId("cex-batch").length).toBeGreaterThan(0);
  });

  it("加载失败给重试入口；首次加载给占位", async () => {
    const view = await renderChain(<ChainSection />, { cex_positions: new Error("HTTP 502") });
    expect(screen.getByRole("region", { name: "CEX 估算批次" })).toHaveTextContent("数据加载失败");
    view.unmount();
    await renderChain(<ChainSection />, { skipLoad: true });
    expect(screen.queryByText("暂无数据")).toBeNull();
    expect(screen.getAllByRole("region").length).toBeGreaterThan(0);
  });

  it("延迟与过期按各块自己的频率标记", async () => {
    const view = await renderChain(<ChainSection />, { nowMs: GENERATED + 120_000 });
    expect(within(screen.getByRole("region", { name: "HL 清算地图 · 实测" })).getByText("数据延迟")).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "CEX 估算批次" })).not.toHaveTextContent("数据延迟");
    view.unmount();
    await renderChain(<ChainSection />, { nowMs: GENERATED + 1_000_000 });
    expect(screen.getAllByText("数据过期")).toHaveLength(MEASURED.length + ESTIMATED.length);
  });
});

describe("ChainSection 日志", () => {
  let entries: LogEntry[] = [];
  const events = (): readonly string[] => entries.map((entry) => entry.event);

  beforeEach(() => {
    entries = [];
    setLogSink((entry) => {
      if (entry.logger === "features.chain") entries = [...entries, entry];
    });
  });

  it("三个块各记一次状态，内容不变的刷新不重复记", async () => {
    const { services } = await renderChain(<ChainSection />, { hl_positions: censusEnvelope() });
    expect([...events()].sort()).toEqual(["cex.state", "hl.state", "liq_est.state"]);
    expect(entries.find((entry) => entry.event === "hl.state")?.ctx).toMatchObject({ coverageState: "census", hasMap: false });
    await act(async () => {
      await services.blockStore.refresh("hl_positions");
    });
    expect(entries).toHaveLength(3);
  });

  it("覆盖状态变了要再记一条", async () => {
    const { services } = await renderChain(<ChainSection />, { hl_positions: censusEnvelope() });
    services.replies.hl_positions = {
      status: "ok",
      envelope: { ...hlEnvelope(), generated_ms: GENERATED + 60_000, content_hash: "f".repeat(64) },
      etag: '"next"',
    };
    await act(async () => {
      await services.blockStore.refresh("hl_positions");
    });
    const states = entries.filter((entry) => entry.event === "hl.state");
    expect(states.map((entry) => entry.ctx["coverageState"])).toEqual(["census", "ok"]);
  });

  it("未校准的块里带了金额时记一条警告", async () => {
    const { profiles } = blockFixture("liq_est").payload;
    const leaked = profiles.map((p) => ({ ...p, bands: p.bands.map((b) => ({ ...b, amount_m: 5 })) }));
    await renderChain(<ChainSection />, { liq_est: liqEstEnvelope({ profiles: leaked }) });
    const warning = entries.find((entry) => entry.event === "liq_est.uncalibrated_amounts");
    expect(warning?.level).toBe("warn");
    expect(warning?.ctx["bands"]).toBe(leaked.flatMap((p) => p.bands).length);
  });
});
