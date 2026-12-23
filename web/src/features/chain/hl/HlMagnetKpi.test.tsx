import { cleanup, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { blockFixture } from "../../../test/fixtures.ts";
import type { FakeOptions } from "../../../test/render.tsx";
import { censusEnvelope, hlCoverage, hlEnvelope, renderChain } from "../testSupport.ts";
import { HlMagnetKpi } from "./HlMagnetKpi.tsx";

const envelope = blockFixture("hl_positions");
const liqMap = envelope.payload.liq_map!;
const GENERATED = envelope.generated_ms;

async function cell(options: FakeOptions & { readonly skipLoad?: boolean } = {}) {
  await renderChain(<HlMagnetKpi />, options);
  return screen.getByRole("group", { name: "HL 清算磁力" });
}

describe("HlMagnetKpi", () => {
  it("给出偏向、两侧金额与最重档位、覆盖率，并标「实测」", async () => {
    const kpi = await cell();
    expect(kpi).toHaveTextContent("+0.22");
    expect(kpi).toHaveTextContent("偏向上方");
    expect(kpi).toHaveTextContent("上方 $649.7M @ 102,375");
    expect(kpi).toHaveTextContent("下方 $413.0M @ 90,875");
    expect(kpi).toHaveTextContent("覆盖率 79.1%");
    expect(within(kpi).getByText("实测")).toBeInTheDocument();
  });

  it.each([
    ["down", -0.31, "偏向下方", "−0.31"],
    ["balanced", 0.02, "上下均衡", "+0.02"],
  ] as const)("偏向 %s", async (label, bias, word, value) => {
    const magnet = { ...liqMap.magnet!, label, bias };
    const kpi = await cell({ hl_positions: hlEnvelope({ liq_map: { ...liqMap, magnet } }) });
    expect(kpi).toHaveTextContent(word);
    expect(kpi).toHaveTextContent(value);
  });

  it("普查阶段写原因，不写 0 也不写「均衡」", async () => {
    const kpi = await cell({ hl_positions: censusEnvelope() });
    expect(kpi).toHaveTextContent("地址普查中");
    expect(kpi).toHaveTextContent("覆盖率 12.4%");
    expect(kpi).not.toHaveTextContent(/均衡|0\.00/);
  });

  it("取不到全市场 OI 时写「取不到 OI」，不写成普查中", async () => {
    const coverage = hlCoverage({ state: "census", pct: null });
    const kpi = await cell({ hl_positions: censusEnvelope({ coverage, price: null }) });
    expect(kpi).toHaveTextContent("取不到 OI");
    expect(kpi).not.toHaveTextContent("地址普查中");
  });

  it.each([
    ["warming", "覆盖率不足"],
    ["ok", "待清算额不足"],
  ] as const)("地图有、磁力没有（%s）写「%s」", async (state, text) => {
    const kpi = await cell({
      hl_positions: hlEnvelope({ coverage: hlCoverage({ state }), liq_map: { ...liqMap, magnet: null } }),
    });
    expect(kpi).toHaveTextContent(text);
  });

  it("覆盖达标却没有地图时写「本轮没有算出」", async () => {
    expect(await cell({ hl_positions: hlEnvelope({ liq_map: null }) })).toHaveTextContent("本轮没有算出");
  });

  it("延迟与过期都有标记，过期后去掉方向色条", async () => {
    const delayed = await cell({ nowMs: GENERATED + 120_000 });
    expect(within(delayed).getByRole("status")).toHaveTextContent("数据延迟");
    expect(delayed).toHaveClass("kpi--up");
    cleanup();
    const stale = await cell({ nowMs: GENERATED + 600_000 });
    expect(within(stale).getByRole("status")).toHaveTextContent("数据过期");
    expect(stale).not.toHaveClass("kpi--up");
  });

  it("算不出磁力而且数据过期时，两件事都写出来", async () => {
    const kpi = await cell({ hl_positions: censusEnvelope(), nowMs: GENERATED + 600_000 });
    expect(kpi).toHaveTextContent("地址普查中");
    expect(within(kpi).getByRole("status")).toHaveTextContent("数据过期");
  });

  it.each([
    ["没有数据", { hl_positions: null }, "暂无数据"],
    ["加载失败", { hl_positions: new Error("HTTP 502") }, "加载失败"],
    ["加载中", { skipLoad: true }, "加载中"],
  ] as const)("%s时各有说法", async (_, options, text) => {
    expect(await cell(options)).toHaveTextContent(text);
  });
});
