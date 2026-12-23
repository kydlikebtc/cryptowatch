import { describe, expect, it } from "vitest";

import { MAX_LAYER_CELLS, parseEnvelope } from "../../../contract/index.ts";
import { rawFixture } from "../../../test/fixtures.ts";
import { PERF_BLOCKS, isPerfBlock, worstCaseEnvelopes } from "./worstCase.ts";
import type { RawEnvelopes } from "./worstCase.ts";

const raw = Object.fromEntries(PERF_BLOCKS.map((name) => [name, rawFixture(name)])) as RawEnvelopes;
const worst = worstCaseEnvelopes(raw);

describe("最坏样例", () => {
  it.each(PERF_BLOCKS)("%s 仍符合契约", (name) => {
    expect(() => parseEnvelope(name, structuredClone(worst[name]))).not.toThrow();
  });

  it("每个视图的四层都填满单元上限，每一列都有单元、K 线与泳道值", () => {
    for (const view of worst.panorama.payload.views) {
      for (const layer of [view.net, view.quad, view.hl, view.big]) {
        expect(layer!.cells).toHaveLength(MAX_LAYER_CELLS);
        expect(new Set(layer!.cells.map(([col]) => col)).size).toBe(view.cols);
        expect(new Set(layer!.cells.map(([col, px]) => `${col}:${px}`)).size).toBe(MAX_LAYER_CELLS);
      }
      expect(view.candles).toHaveLength(view.cols);
      expect(view.lanes.oi_btc.every((value) => value !== null)).toBe(true);
    }
  });

  it("K 线的高低点包住开收；结构条目两侧各 60 条", () => {
    for (const [, open, high, low, close] of worst.panorama.payload.views[5]!.candles) {
      expect(high).toBeGreaterThanOrEqual(Math.max(open, close));
      expect(low).toBeLessThanOrEqual(Math.min(open, close));
    }
    for (const block of [worst.ladder.payload, worst.chain_ladder.payload]) {
      expect([block.upcoming.length, block.past.length]).toEqual([60, 60]);
    }
  });

  it("生成是确定性的，且不改动传入的数据", () => {
    const copy = structuredClone(raw);
    expect(worstCaseEnvelopes(raw)).toEqual(worst);
    expect(raw).toEqual(copy);
  });

  it("只认全景图用到的块", () => {
    expect([isPerfBlock("panorama"), isPerfBlock("core")]).toEqual([true, false]);
  });
});
