import { describe, expect, it } from "vitest";

import { blockFixture } from "../../../test/fixtures.ts";
import { computeLayout } from "../geometry/layout.ts";
import { cursorAt, hitMarks, moveCursor, rebaseCursor } from "./cursor.ts";
import type { Cursor, CursorGeometry } from "./cursor.ts";
import { collectStructures, placeLines, placeMarkers } from "./structures.ts";

const view = blockFixture("panorama").payload.views[3]!;
const layout = computeLayout({ width: 1200, scale: 1, show: { liq: true, pos: true, lanes: true } });
const GEO: CursorGeometry = { layout, window: { lo: 0, hi: 48 }, domain: { lo: 96_000, hi: 99_000 } };
/** 看全图：连未收盘的那一列一起。 */
const WIDE: CursorGeometry = { ...GEO, window: { lo: 0, hi: 49 } };
const { main } = layout;

describe("换数据之后的光标", () => {
  const at = (col: number | null): Cursor => ({ region: col === null ? "liq" : "main", col, price: 97_000, source: "keyboard" });
  const moved = (cols: number) => ({ ...view, start_ms: view.start_ms + cols * view.col_ms });

  it("同一视图右移时跟着原来的时刻走，移出左边界就收起", () => {
    expect(rebaseCursor(at(10), view, moved(3))).toEqual(at(7));
    expect(rebaseCursor(at(2), view, moved(3))).toBeNull();
    const same = at(10);
    expect(rebaseCursor(same, view, { ...view })).toBe(same);
    expect(rebaseCursor(null, view, moved(3))).toBeNull();
  });

  it("换了视图、列数或列宽就收起；只有价格的光标保留", () => {
    const other = blockFixture("panorama").payload.views[5]!;
    expect(rebaseCursor(at(10), other, view)).toBeNull();
    expect(rebaseCursor(at(10), view, { ...view, cols: 40 })).toBeNull();
    expect(rebaseCursor(at(10), view, { ...view, col_ms: view.col_ms * 2 })).toBeNull();
    expect(rebaseCursor(at(null), other, view)).toEqual(at(null));
  });
});

describe("未收盘的那一列上的光标", () => {
  const at = (col: number): Cursor => ({ region: "main", col, price: 97_000, source: "keyboard" });

  it("指针能指到它；没有这一列时归到最后一根已收盘的", () => {
    const x = main.x + (main.width * 48.5) / 49;
    expect(cursorAt(x, main.y + 5, WIDE, view)).toMatchObject({ region: "main", col: 48 });
    expect(cursorAt(x, main.y + 5, WIDE, { ...view, live_candle: null })!.col).toBe(47);
  });

  it("收盘后跟着变成最后一根已收盘的；这一列没了就收起", () => {
    const next = { ...view, start_ms: view.start_ms + view.col_ms };
    expect(rebaseCursor(at(48), view, next)).toEqual(at(47));
    expect(rebaseCursor(at(48), view, { ...view, live_candle: null })).toBeNull();
  });
});

describe("指针 → 光标", () => {
  it("主画布给出列与价格", () => {
    const cursor = cursorAt(main.x + main.width * 0.5, main.y + main.height / 2, GEO, view)!;
    expect(cursor).toMatchObject({ region: "main", col: 24, source: "pointer" });
    expect(cursor.price).toBeCloseTo(97_500, 6);
  });

  it("时间泳道只有列，剖面泳道只有价格，空白处为 null", () => {
    const cvd = layout.lanes!.cvd;
    expect(cursorAt(cvd.x + 1, cvd.y + 1, GEO, view)).toMatchObject({ region: "cvd", col: 0, price: null });
    const liq = cursorAt(layout.liq!.x + 5, main.y, GEO, view)!;
    expect(liq).toMatchObject({ region: "liq", col: null });
    expect(liq.price).toBeCloseTo(99_000, 6);
    expect(cursorAt(1, 1, GEO, view)).toBeNull();
  });
});

describe("键盘移动", () => {
  it("第一次出现在最新一列、价格中间；每次一列 / 一个价格桶", () => {
    const first = moveCursor(null, "left", WIDE, view);
    // 夹具的 24 小时视图有未收盘的那一列，排在 48 列之后。
    expect(first).toEqual({ region: "main", col: 48, price: 97_625, source: "keyboard" });
    expect(moveCursor(first, "left", WIDE, view).col).toBe(47);
    expect(moveCursor(first, "right", WIDE, view).col).toBe(48);
    expect(moveCursor(first, "up", GEO, view).price).toBe(97_875);
    expect(moveCursor(first, "down", GEO, view).price).toBe(97_375);
  });

  it("没有未收盘那一列时，最新一列是最后一根已收盘的", () => {
    const closed = { ...view, live_candle: null };
    const first = moveCursor(null, "left", GEO, closed);
    expect(first.col).toBe(47);
    expect(moveCursor(first, "right", GEO, closed).col).toBe(47);
  });

  it("到边界就停；从时间泳道上接手时补上价格", () => {
    const top = moveCursor({ region: "main", col: 0, price: 98_990, source: "keyboard" }, "up", GEO, view);
    expect(top.price).toBe(98_875);
    const low = moveCursor({ region: "main", col: 0, price: 96_010, source: "keyboard" }, "down", GEO, view);
    expect(low.price).toBe(96_125);
    const from = moveCursor({ region: "cvd", col: 5, price: null, source: "pointer" }, "left", GEO, view);
    expect(from).toMatchObject({ region: "main", col: 4, price: 97_625 });
    const profile = moveCursor({ region: "liq", col: null, price: 97_000, source: "pointer" }, "left", GEO, view);
    expect(profile).toMatchObject({ col: 46 });
  });
});

describe("命中结构线与标记", () => {
  const set = collectStructures([blockFixture("ladder").payload, blockFixture("chain_ladder").payload]);
  const off = new Set<string>();
  const shared = { off, domain: GEO.domain, rect: main };
  const { lines } = placeLines({ items: set.upcoming, ...shared });
  const markers = placeMarkers({ items: set.past, ...shared, window: GEO.window, view });

  const at = (col: number, price: number, source: Cursor["source"] = "pointer") =>
    hitMarks({
      cursor: { region: "main", col, price, source },
      domain: GEO.domain,
      main,
      binUsd: view.bin_usd,
      lines,
      markers,
    });

  it("结构线取最近的一条；标记要在同一列", () => {
    const line = lines[3]!;
    expect(at(0, line.item.price).line!.y).toBe(line.y);
    const marker = markers[0]!;
    expect(at(marker.col, marker.item.price).marker!.y).toBe(marker.y);
    expect(at(marker.col === 0 ? 40 : 0, marker.item.price).marker?.key).not.toBe(marker.key);
  });

  it("太远不算；键盘光标的容差放宽到半个价格桶", () => {
    const [marker] = markers;
    const alone = { domain: GEO.domain, main, lines: [], markers: [marker!], binUsd: view.bin_usd };
    const price = marker!.item.price + 100;
    const cursor = { region: "main" as const, col: marker!.col, price };
    expect(hitMarks({ ...alone, cursor: { ...cursor, source: "pointer" } }).marker).toBeNull();
    expect(hitMarks({ ...alone, cursor: { ...cursor, source: "keyboard" } }).marker).toBe(marker);
  });

  it("不在主画布上时都为 null", () => {
    const cursor = { region: "cvd" as const, col: 3, price: null, source: "pointer" as const };
    const input = { cursor, domain: GEO.domain, main, binUsd: 250, lines, markers };
    expect(hitMarks(input)).toEqual({ line: null, marker: null });
  });
});
