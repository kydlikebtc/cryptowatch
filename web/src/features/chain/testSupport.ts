import { act } from "@testing-library/react";
import type { ReactNode } from "react";

import type { CexPositionsBlock, EnvelopeByBlock, HlCoverage, HlPositionsBlock, LiqEstBlock } from "../../contract/index.ts";
import { blockFixture } from "../../test/fixtures.ts";
import { fakeServices, renderWithApp } from "../../test/render.tsx";
import type { FakeOptions } from "../../test/render.tsx";

/** 只给本目录的测试用：改几个字段的信封，以及「块已经拉完」的渲染。 */

const CHAIN_BLOCKS = ["hl_positions", "cex_positions", "liq_est"] as const;

export function hlEnvelope(patch: Partial<HlPositionsBlock> = {}): EnvelopeByBlock["hl_positions"] {
  const base = blockFixture("hl_positions");
  return { ...base, payload: { ...base.payload, ...patch } };
}

export function hlCoverage(patch: Partial<HlCoverage>): HlCoverage {
  return { ...blockFixture("hl_positions").payload.coverage, ...patch };
}

/** 首轮普查：覆盖率不够，地图 / 四象限 / 成本带都是 null。 */
export function censusEnvelope(patch: Partial<HlPositionsBlock> = {}): EnvelopeByBlock["hl_positions"] {
  return hlEnvelope({
    coverage: hlCoverage({ state: "census", pct: 12.4, tracked_usd_m: 358 }),
    liq_map: null,
    quadrants: null,
    net_upnl_pct: null,
    cost_bands: null,
    ...patch,
  });
}

export function cexEnvelope(patch: Partial<CexPositionsBlock> = {}): EnvelopeByBlock["cex_positions"] {
  const base = blockFixture("cex_positions");
  return { ...base, payload: { ...base.payload, ...patch } };
}

export function liqEstEnvelope(patch: Partial<LiqEstBlock> = {}): EnvelopeByBlock["liq_est"] {
  const base = blockFixture("liq_est");
  return { ...base, payload: { ...base.payload, ...patch } };
}

/** 三个链上块都拉完一轮之后再渲染；`skipLoad` 用来看首次加载中的样子。 */
export async function renderChain(ui: ReactNode, options: FakeOptions & { readonly skipLoad?: boolean } = {}) {
  const { skipLoad = false, ...fake } = options;
  const services = fakeServices(fake);
  if (!skipLoad) await Promise.all(CHAIN_BLOCKS.map((name) => services.blockStore.refresh(name)));
  const view = renderWithApp(ui, { services });
  // 等会话那一轮微任务落定，免得测试结束后才更新状态
  await act(async () => {
    await Promise.resolve();
  });
  return view;
}
