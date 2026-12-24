import { describe, expect, it } from "vitest";

import { APP_CONFIG } from "../../../config.ts";
import type { Candle } from "../../../contract/index.ts";
import { createLiveReader, extendTail, liveBase, mergeLive } from "./live.ts";
import type { LiveTick, PriceTail } from "./live.ts";

const MIN = 60_000;
const OPEN = 1_797_674_400_000;
const COL = 5 * MIN;
const CANDLE: Candle = [OPEN, 100, 110, 95, 105, 7];
const { staleMs } = APP_CONFIG.terminal.price;
const baseAt = (offsetMs: number, candle: Candle = CANDLE, colMs = COL) =>
  liveBase({ live_candle: candle, col_ms: colMs }, OPEN + offsetMs)!;
const BASE = baseAt(2 * MIN + 7_000);

function feed(ticks: readonly LiveTick[], start: PriceTail = []): PriceTail {
  return ticks.reduce(extendTail, start);
}
const at = (offsetMs: number, price: number): LiveTick => ({ tsMs: OPEN + offsetMs, price });

describe("未收盘的 K 线", () => {
  it("快照没有这一根时不造", () => {
    expect(liveBase({ live_candle: null, col_ms: COL }, OPEN)).toBeNull();
  });

  it("没有实时价时就是快照原样", () => {
    expect(mergeLive(BASE, [])).toBe(CANDLE);
  });

  it("实时价只推收盘与高低点，开盘与量不动", () => {
    expect(mergeLive(BASE, feed([at(130_000, 107)]))).toEqual([OPEN, 100, 110, 95, 107, 7]);
    expect(mergeLive(BASE, feed([at(130_000, 120)]))).toEqual([OPEN, 100, 120, 95, 120, 7]);
    expect(mergeLive(BASE, feed([at(130_000, 90)]))).toEqual([OPEN, 100, 110, 90, 90, 7]);
  });

  it("冲高回落、跨分钟的高低点都留着", () => {
    const tail = feed([at(125_000, 118), at(126_000, 104), at(185_000, 92), at(186_000, 101)]);
    expect(mergeLive(BASE, tail)).toEqual([OPEN, 100, 118, 92, 101, 7]);
  });

  it("换快照时，刚走完但分钟条还没入库的那一分钟不丢高低点", () => {
    const tail = feed([at(125_000, 118), at(150_000, 90), at(186_000, 101)]);
    // 第 3 分 7 秒的快照：第 2 分钟的条还没入库，底子的高低点仍是老的
    expect(mergeLive(baseAt(3 * MIN + 7_000), tail)).toEqual([OPEN, 100, 118, 90, 101, 7]);
    // 入库之后底子里已经有了，并进去也不变
    expect(mergeLive(baseAt(4 * MIN + 7_000, [OPEN, 100, 119, 89, 102, 9]), tail)).toEqual([OPEN, 100, 119, 89, 102, 9]);
  });

  it.each([
    [staleMs, 107],
    [staleMs + 1, 105],
  ])("快照生成时实时价已停 %i 毫秒：收盘取 %i", (ageMs, close) => {
    const tail = feed([at(130_000, 107)]);
    expect(mergeLive(baseAt(130_000 + ageMs), tail)[4]).toBe(close);
  });

  it("列边界：起点那一刻算，终点那一刻属于下一列", () => {
    const fresh = baseAt(0);
    expect(mergeLive(fresh, feed([at(-1, 200)]))).toBe(CANDLE);
    expect(mergeLive(fresh, feed([at(COL, 200)]))).toBe(CANDLE);
    expect(mergeLive(fresh, feed([at(0, 106)]))[4]).toBe(106);
    expect(mergeLive(fresh, feed([at(COL - 1, 106)]))[4]).toBe(106);
  });

  it("价格走到下一列、新快照还没来：停在这一列最后的样子", () => {
    const tail = feed([at(280_000, 130), at(290_000, 108), at(COL + 1_000, 200)]);
    expect(mergeLive(BASE, tail)).toEqual([OPEN, 100, 130, 95, 108, 7]);
  });

  it("乱序的、重复的原样返回", () => {
    const tail = feed([at(130_000, 106)]);
    expect(extendTail(tail, at(129_000, 200))).toBe(tail);
    expect(extendTail(tail, at(130_000, 106))).toBe(tail);
  });

  it("换到下一列后不带上一列的价格", () => {
    const next = liveBase({ live_candle: [OPEN + COL, 106, 107, 105, 106, 1], col_ms: COL }, OPEN + COL + MIN)!;
    const tail = feed([at(280_000, 130)]);
    expect(mergeLive(next, tail)).toBe(next.candle);
    expect(mergeLive(next, extendTail(tail, at(COL + MIN + 1_000, 108)))).toEqual([OPEN + COL, 106, 108, 105, 108, 1]);
  });

  it("只留最近两小时：最宽的一列用得到的都在", () => {
    const tail = feed(Array.from({ length: 200 }, (_, minute) => at(minute * MIN, minute === 80 ? 300 : 105)));
    expect(tail).toHaveLength(120);
    const wide = liveBase({ live_candle: [OPEN + 80 * MIN, 100, 110, 95, 105, 7], col_ms: 120 * MIN }, OPEN + 199 * MIN)!;
    expect(mergeLive(wide, tail)[2]).toBe(300);
  });

  it("数值没变时给回同一个对象，变了才换", () => {
    let tail = feed([at(130_000, 107)]);
    const read = createLiveReader(BASE, () => tail);
    const first = read();
    tail = feed([at(131_000, 107), at(COL + 1_000, 300)], tail);
    expect(read()).toBe(first);
    tail = feed([at(130_000, 107), at(132_000, 108)]);
    expect(read()).toEqual([OPEN, 100, 110, 95, 108, 7]);
    expect(createLiveReader(null, () => tail)()).toBeNull();
  });
});
