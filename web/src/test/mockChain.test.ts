import { describe, expect, it } from "vitest";

import { CHAIN_BLOCK_NAMES, isChainBlock, shiftChainPayload } from "../../mock/mockChain.ts";
import { TERMINAL_BLOCK_NAMES, parseEnvelope } from "../contract/index.ts";
import type { EnvelopeByBlock } from "../contract/index.ts";
import { blockFixture, rawFixture } from "./fixtures.ts";

/** dev:mock 的链上块：平移时刻之后仍要过得了契约校验，否则本机看到的会是「数据格式不符」。 */
const DELTA = 33 * 86_400_000 + 5 * 3_600_000 + 7 * 60_000 + 123;

function shifted<N extends (typeof CHAIN_BLOCK_NAMES)[number]>(name: N): EnvelopeByBlock[N] {
  const raw = rawFixture(name) as { generated_ms: number; payload: unknown };
  const moved = { ...raw, generated_ms: raw.generated_ms + DELTA, payload: shiftChainPayload(raw.payload, DELTA) };
  return parseEnvelope(name, moved);
}

describe("mock · 链上服务的块", () => {
  it.each(CHAIN_BLOCK_NAMES)("%s 平移后仍合契约", (name) => {
    expect(shifted(name).generated_ms).toBe(blockFixture(name).generated_ms + DELTA);
  });

  it("链上的块（含哨兵体检）都在终端页的订阅范围里", () => {
    expect(CHAIN_BLOCK_NAMES).toContain("chain_sentinel_stats");
    for (const name of CHAIN_BLOCK_NAMES) expect(TERMINAL_BLOCK_NAMES).toContain(name);
    expect(isChainBlock("panorama")).toBe(true);
    expect(isChainBlock("ladder")).toBe(false);
  });

  it("全景图：列宽不变，列起点与 K 线按列宽的整数倍平移，仍对齐网格", () => {
    const before = blockFixture("panorama").payload.views;
    const after = shifted("panorama").payload.views;
    for (const [index, view] of after.entries()) {
      const old = before[index]!;
      const step = view.start_ms - old.start_ms;
      expect(view.col_ms).toBe(old.col_ms);
      expect(step % view.col_ms).toBe(0);
      expect(DELTA - step).toBeLessThan(view.col_ms);
      expect(view.candles.map((candle) => candle[0])).toEqual(old.candles.map((candle) => candle[0] + step));
    }
  });

  it("时长不动、整点时刻仍在整点、空值保持空值，且不改输入", () => {
    const raw = rawFixture("hl_positions") as { payload: unknown };
    const copy = structuredClone(raw);
    shiftChainPayload(raw.payload, DELTA);
    expect(raw).toEqual(copy);
    const latency = (name: "hl_positions", moved: boolean) =>
      (moved ? shifted(name) : blockFixture(name)).payload.data_health.map((source) => source.latency_ms);
    expect(latency("hl_positions", true)).toEqual(latency("hl_positions", false));
    for (const item of shifted("cex_positions").payload.batches.flatMap((venue) => venue.items)) {
      expect(item.first_ms % 3_600_000).toBe(0);
    }
    expect(shifted("liq_est").payload.calibration.as_of_ms).toBe(blockFixture("liq_est").payload.calibration.as_of_ms);
  });
});
