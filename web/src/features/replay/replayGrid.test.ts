import { describe, expect, it } from "vitest";

import { DEFAULT_STEP_MS, STEPS, neighbour, sliderRange } from "./replayGrid.ts";
import { parseAt, withAt } from "./replayUrl.ts";

const MIN = 60_000;
/** 2026-12-20 06:35:00Z，正好在 5 分钟格上。 */
const GRID = Date.UTC(2026, 11, 20, 6, 35);
const FIVE = 5 * MIN;

describe("回放时刻在地址里的写法", () => {
  it("读取毫秒时间戳；其余写法一律当作没有", () => {
    const read = (query: string) => parseAt(new URLSearchParams(query));
    expect(read(`at=${GRID}`)).toBe(GRID);
    for (const bad of ["", "at=", "at=abc", "at=-5", "at=1.5", "at=0", "at=1e13", "at=99999999999999999999"]) {
      expect(read(bad)).toBeNull();
    }
  });

  it("写入与去掉时保留别的参数，不改原对象", () => {
    const before = new URLSearchParams("tab=rules");
    const after = withAt(before, GRID);
    expect(after.toString()).toBe(`tab=rules&at=${GRID}`);
    expect(before.toString()).toBe("tab=rules");
    expect(withAt(after, null).toString()).toBe("tab=rules");
  });
});

describe("前一格 / 后一格", () => {
  const bounds = { minMs: GRID - 60 * MIN, maxMs: GRID + 60 * MIN };

  it("在格上时走一整格，不在格上时先对齐到相邻的格", () => {
    expect(neighbour(GRID, -1, FIVE, bounds)).toBe(GRID - FIVE);
    expect(neighbour(GRID, 1, FIVE, bounds)).toBe(GRID + FIVE);
    expect(neighbour(GRID + 90_000, -1, FIVE, bounds)).toBe(GRID);
    expect(neighbour(GRID + 90_000, 1, FIVE, bounds)).toBe(GRID + FIVE);
  });

  it("不越过可回看的范围；已经到头时返回 null", () => {
    const tight = { minMs: GRID - MIN, maxMs: GRID + 2 * MIN };
    expect(neighbour(GRID, -1, FIVE, tight)).toBe(GRID - MIN);
    expect(neighbour(GRID, 1, FIVE, tight)).toBe(GRID + 2 * MIN);
    expect(neighbour(GRID - MIN, -1, FIVE, tight)).toBeNull();
    expect(neighbour(GRID + 2 * MIN, 1, FIVE, tight)).toBeNull();
  });

  it("在范围之外时一步回到范围内（例如打开了一条很旧的链接）", () => {
    expect(neighbour(bounds.minMs - 600 * MIN, 1, FIVE, bounds)).toBe(bounds.minMs);
    expect(neighbour(bounds.maxMs + 600 * MIN, -1, FIVE, bounds)).toBe(bounds.maxMs);
  });

  it("还不知道范围时照样能走", () => {
    expect(neighbour(GRID, -1, FIVE, null)).toBe(GRID - FIVE);
  });

  it("步长选项里有默认值", () => {
    expect(STEPS.map((step) => step.ms)).toContain(DEFAULT_STEP_MS);
  });
});

describe("滑块范围", () => {
  it("起点向上取整到格上，免得滑到最左边就超出可回看范围", () => {
    expect(sliderRange({ minMs: GRID - FIVE + 1, maxMs: GRID + 7 * MIN }, FIVE)).toEqual({
      minMs: GRID,
      maxMs: GRID + 7 * MIN,
    });
  });

  it("范围不足一格或未知时没有滑块可用", () => {
    expect(sliderRange({ minMs: GRID + 1, maxMs: GRID + MIN }, FIVE)).toBeNull();
    expect(sliderRange(null, FIVE)).toBeNull();
  });
});
