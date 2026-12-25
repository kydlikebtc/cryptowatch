import { describe, expect, it } from "vitest";

import { blockFixture } from "../../../test/fixtures.ts";
import type { Cursor } from "./cursor.ts";
import { describeCursor, detailText } from "./describe.ts";
import type { DetailInput } from "./describe.ts";
import { heatCells, mergeCells } from "./heat.ts";
import type { HeatKind } from "./heat.ts";
import { liveBatches } from "./profile.ts";
import { collectStructures } from "./structures.ts";
import { heatText, summarize, tableRows, TABLE_COLUMNS } from "./summary.ts";

const panorama = blockFixture("panorama").payload;
const view = panorama.views[3]!;
const hl = blockFixture("hl_positions").payload;
const liqEst = blockFixture("liq_est").payload;
const cex = blockFixture("cex_positions").payload;
const ladder = blockFixture("ladder").payload;
const chain = blockFixture("chain_ladder").payload;

function input(cursor: Partial<Cursor>, patch: Partial<DetailInput> = {}): DetailInput {
  return {
    cursor: { region: "main", col: 10, price: 97_000, source: "pointer", ...cursor },
    view,
    heat: "net",
    cells: heatCells(view, "net"),
    step: { cols: 1, bins: 1 },
    hits: { line: null, marker: null },
    hl,
    liqEst,
    liqProfile: "major",
    cex,
    live: view.live_candle,
    ...patch,
  };
}

describe("主画布明细", () => {
  it("给出这一列的 K 线与当前单元；推断类标明", () => {
    const [col, px, net] = view.net!.cells[20]!;
    const sections = describeCursor(input({ col, price: px + 1 }));
    expect(sections[0]!.rows.map(([label]) => label)).toEqual(["开 / 收", "高 / 低", "成交量"]);
    expect(sections[1]).toMatchObject({ basis: "inferred" });
    expect(sections[1]!.rows[0]![1]).toContain(net < 0 ? "−" : "+");
  });

  it.each<[HeatKind, string]>([
    ["quad", "开多"],
    ["hl", "多头加仓"],
    ["big", "主动买 / 卖"],
  ])("%s 图层的行名", (heat, label) => {
    const cells = heatCells(view, heat)!;
    const cell = cells[0]!;
    const sections = describeCursor(input({ col: cell.col, price: cell.px }, { heat, cells }));
    expect(sections[1]!.rows[0]![0]).toBe(label);
    expect(sections[1]!.basis).toBe(heat === "quad" ? "inferred" : "measured");
  });

  it("空单元说「没有量」；热图关掉时没有这一段；缺 K 线的列说明没有数据", () => {
    expect(describeCursor(input({ price: 10 }))[1]!.rows).toEqual([["本单元", "没有量"]]);
    expect(describeCursor(input({}, { heat: null, cells: null }))).toHaveLength(1);
    const holed = { ...view, candles: [] };
    expect(describeCursor(input({}, { view: holed }))[0]!.rows).toEqual([["K 线", "这一列没有数据"]]);
  });

  it("合并显示时按画出来的那一格给数，并写明是几列合计", () => {
    const step = { cols: 2, bins: 4 };
    const cells = mergeCells(heatCells(view, "net")!, step, view.bin_usd, "net");
    const cell = cells.find((entry) => entry.col >= 2)!;
    const inCell = { col: cell.col + 1, price: cell.px + view.bin_usd * 3.5 };
    const heat = describeCursor(input(inCell, { cells, step }))[1]!;
    expect(heat.title).toContain("2 列合计");
    expect(heat.rows[0]![1]).not.toBe("没有量");
  });

  it("CEX 批次的金额是下限，带「≥」；其他类别不带", () => {
    const { past, upcoming } = collectStructures([ladder, chain]);
    const amount = (entry: (typeof past)[number]) =>
      new Map(describeCursor(input({}, { hits: { line: { ...entry, y: 0, labelled: true }, marker: null } })).at(-1)!.rows).get("名义金额");
    expect(amount(past.find((entry) => entry.item.cat === "cex_batch")!)).toMatch(/^≥ \$/);
    expect(amount(upcoming.find((entry) => entry.item.cat === "hl_liq")!)).toMatch(/^\$/);
  });

  it("命中的标记与结构线带上服务端给的键值；估算类标推断", () => {
    const set = collectStructures([ladder, chain]);
    const marker = set.past.find((entry) => entry.category.id === "cex_batch")!;
    const line = set.upcoming.find((entry) => entry.category.id === "options")!;
    const hits = { marker: { ...marker, col: 0, x: 0, y: 0, dir: 1 as const }, line: { ...line, y: 0, labelled: true } };
    const sections = describeCursor(input({}, { hits }));
    expect(sections[2]).toMatchObject({ title: marker.item.label, basis: "inferred" });
    expect(sections[2]!.rows).toContainEqual(["方向", "偏多"]);
    expect(sections[2]!.rows).toContainEqual(marker.item.kv[0]);
    expect(sections[3]).toMatchObject({ title: line.item.label, basis: null });
  });
});

describe("泳道明细", () => {
  it("时间泳道：净量、累计、OI、强平额（下限带 ≥）", () => {
    const [section] = describeCursor(input({ region: "cvd", price: null }));
    const rows = new Map(section!.rows);
    expect([...rows.keys()]).toEqual(["本列主动净量", "CVD（视图内累计）", "三所 OI（单边）", "多头 / 空头被强平（币安+Bybit）"]);
    expect(rows.get("多头 / 空头被强平（币安+Bybit）")).toContain("≥");
    const none = { ...view, lanes: { ...view.lanes, oi_btc: view.lanes.oi_btc.map(() => null) } };
    const empty = describeCursor(input({ region: "oi", price: null }, { view: none }))[0]!;
    expect(new Map(empty.rows).get("三所 OI（单边）")).toBe("—");
  });

  it("清算带：实测与模型分两段", () => {
    const bin = hl.liq_map!.bins[3]!;
    const sections = describeCursor(input({ region: "liq", col: null, price: bin.px + 1 }));
    expect(sections.map((section) => section.basis)).toEqual(["measured", "inferred"]);
    expect(sections[0]!.rows[2]).toEqual(["户数", String(bin.n)]);
    const band = liqEst.profiles[1]!.bands[0]!;
    const inBand = describeCursor(input({ region: "liq", col: null, price: (band.px_lo + band.px_hi) / 2 }));
    expect(inBand[1]!.rows[1]![0]).toBe("所在估算带");
    // 未校准：任何地方都不出现美元金额。
    expect(detailText([inBand[1]!])).not.toContain("模型估算额");
  });

  it("范围外写「超出计算范围」，不写 0 或「没有」；范围内的空档说明门槛", () => {
    const price = hl.price!;
    const at = (region: "liq" | "pos", pct: number) => describeCursor(input({ region, col: null, price: price * (1 + pct / 100) }));
    // +17%：清算地图算到 ±20%，估算带只算到 ±15%
    expect(at("liq", 17).map((section) => section.rows)).toEqual([
      [["本价位", "没有名义额达到 $50K 门槛的仓位"]],
      [["本价位", "超出计算范围（现价 ±15%）"]],
    ]);
    for (const pct of [25, -25]) {
      expect(at("liq", pct)[0]!.rows).toEqual([["本价位", "超出计算范围（现价 ±20%）"]]);
      expect(at("pos", pct)[0]!.rows).toEqual([["本价位", "超出计算范围（现价 ±15%）"]]);
    }
    const holed = { ...hl, cost_bands: [] };
    const inside = describeCursor(input({ region: "pos", col: null, price }, { hl: holed }));
    expect(inside[0]!.rows).toEqual([["本价位", "没有持仓成本落在这里"]]);
  });

  it("已校准时才列出模型估算额", () => {
    const profile = liqEst.profiles[1]!;
    const band = { ...profile.bands[0]!, amount_m: 12.5, resonance: true };
    const block = { ...liqEst, profiles: [liqEst.profiles[0]!, { ...profile, bands: [band] }] };
    const price = (band.px_lo + band.px_hi) / 2;
    const [, est] = describeCursor(input({ region: "liq", col: null, price }, { liqEst: block }));
    expect(est!.rows).toContainEqual(["模型估算额", "$12.5M"]);
    expect(est!.rows[1]![1]).toContain("两档共振");
  });

  it("持仓带：HL 成本带与 CEX 批次；批次写「不少于」", () => {
    const venue = cex.batches.find((row) => liveBatches(row).length > 0)!;
    const item = liveBatches(venue)[0]!;
    const sections = describeCursor(input({ region: "pos", col: null, price: item.cost_mid }));
    expect(sections.at(-1)).toMatchObject({ title: "CEX 批次成本区", basis: "inferred" });
    expect(sections.at(-1)!.rows[0]![1]).toContain("不少于");
    expect(describeCursor(input({ region: "pos", col: null, price: 5 }))[0]!.rows[0]![0]).toBe("本价位");
  });

  it("重叠的批次太多时折叠", () => {
    const item = liveBatches(cex.batches[0]!)[0]!;
    const items = Array.from({ length: 6 }, (_, index) => ({ ...item, id: `binance:long:${index}` }));
    const many = { ...cex, batches: [{ ...cex.batches[0]!, items }] };
    const section = describeCursor(input({ region: "pos", col: null, price: item.cost_mid }, { cex: many })).at(-1)!;
    expect(section.rows.at(-1)).toEqual(["其余", "另有 2 条"]);
  });

  it("持仓块缺失、覆盖率不足时不编造明细", () => {
    const none = { hl: null, liqEst: null, cex: null };
    expect(describeCursor(input({ region: "liq", col: null }, none))).toEqual([]);
    expect(describeCursor(input({ region: "pos", col: null }, none))).toEqual([]);
    expect(describeCursor(input({ region: "axis", col: null }))).toEqual([]);
  });
});

describe("文字替代", () => {
  it("摘要覆盖时间、价格、净量、OI、强平与热图", () => {
    const text = summarize("BTC", "binance.perp", view, "net");
    for (const part of ["近 24 小时", "每列 30 分钟", "binance.perp", "最高", "主动净量合计", "三所 OI", "不少于", "推断"]) {
      expect(text).toContain(part);
    }
    expect(summarize("BTC", "binance.perp", panorama.views[5]!, null)).toContain("每列 2 小时");
  });

  it("缺数据时说明没有，不写 0", () => {
    const first = panorama.views[0]!;
    expect(heatText(first, "quad")).toContain("没有数据");
    expect(heatText({ ...view, hl: { min_pos_usd: 1, cells: [] } }, "hl")).toContain("没有量");
    expect(summarize("BTC", "x", first, null)).toContain("没有 OI 数据");
    const nulls = view.lanes.cvd_btc.map(() => null);
    const lanes = { ...view.lanes, cvd_btc: nulls, liq_long_usd_m: nulls, liq_lower_bound: null };
    const text = summarize("BTC", "x", { ...view, candles: [], lanes }, null);
    expect(text).toContain("没有 K 线数据");
    expect(text).toContain("没有主动买卖数据");
    expect(text).toContain("币安+Bybit 多头被强平 没有数据");
    expect(heatText(view, "big")).toContain("实测");
  });

  it("数据表最新在前，缺列显示「—」", () => {
    const rows = tableRows({ ...view, live_candle: null, candles: view.candles.slice(0, -1) });
    expect(rows).toHaveLength(view.cols);
    expect(rows[0]!.key).toBeGreaterThan(rows[1]!.key);
    expect(rows[0]!.cells).toHaveLength(TABLE_COLUMNS.length);
    expect(rows[0]!.cells.slice(1, 5)).toEqual(["—", "—", "—", "—"]);
    expect(rows[1]!.cells[1]).not.toBe("—");
  });

  it("未收盘的那一根排在最前并注明；热图与泳道不外推，写「—」", () => {
    const rows = tableRows(view);
    expect(rows).toHaveLength(view.cols + 1);
    const [live] = rows;
    expect(live!.key).toBe(view.live_candle![0]);
    expect(live!.cells).toHaveLength(TABLE_COLUMNS.length);
    expect(live!.cells[0]).toContain("（未收盘）");
    expect(live!.cells.slice(1, 5)).toEqual(["97,412.50", "97,419.00", "97,403.50", "97,412.50"]);
    expect(new Set(live!.cells.slice(6))).toEqual(new Set(["—"]));
  });
});
