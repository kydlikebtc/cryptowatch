import type {
  Candle,
  CexPositionsBlock,
  HlPositionsBlock,
  LiqEstBlock,
  LiqProfileId,
  PanoramaView,
} from "../../../contract/index.ts";
import { DASH, fmtDateTime, fmtPrice, fmtTime, fmtUsdM } from "../../../lib/format.ts";
import { fmtBtc, fmtLevel } from "../../../lib/formatMarket.ts";
import { ladderAmountText } from "../../terminal/ladder/amount.ts";
import { venueName } from "../../terminal/venues.ts";
import { PANORAMA_CONFIG } from "../config.ts";
import { colToMs } from "../geometry/viewport.ts";
import { candleAt } from "./candles.ts";
import type { Cursor, MarkHits } from "./cursor.ts";
import type { CellStep, HeatCell, HeatKind } from "./heat.ts";
import { cumulative } from "./lanes.ts";
import { liqEstBinUsd, liveBatches } from "./profile.ts";
import type { StructureItem } from "./structures.ts";

/** 光标处的明细：分组的 [名称, 值]。实测与推断分开标，读者一眼能分清。 */

export type Basis = "measured" | "inferred";

export interface DetailSection {
  readonly title: string;
  readonly basis: Basis | null;
  readonly rows: readonly (readonly [label: string, value: string])[];
}

export interface DetailInput {
  readonly cursor: Cursor;
  readonly view: PanoramaView;
  readonly heat: HeatKind | null;
  /** 画布上实际画出来的单元（过密时已合并）；没有数据为 null。 */
  readonly cells: readonly HeatCell[] | null;
  /** 一格合并了几列、几个价格桶。 */
  readonly step: CellStep;
  readonly hits: MarkHits;
  readonly hl: HlPositionsBlock | null;
  readonly liqEst: LiqEstBlock | null;
  readonly liqProfile: LiqProfileId;
  readonly cex: CexPositionsBlock | null;
  /** 未收盘的那一根，已叠上实时价；没有为 null。 */
  readonly live: Candle | null;
}

export const HEAT_NAME: Readonly<Record<HeatKind, string>> = {
  net: "主动净量",
  quad: "四象限足迹",
  hl: "HL 大户足迹",
  big: "大额主动成交",
};

export const HEAT_BASIS: Readonly<Record<HeatKind, Basis>> = {
  net: "inferred",
  quad: "inferred",
  hl: "measured",
  big: "measured",
};

function btc(value: number | null | undefined, signed = false): string {
  const text = fmtBtc(value, { signed });
  return text === DASH ? DASH : `${text} BTC`;
}

function candleRows(candle: Candle | null): DetailSection["rows"] {
  if (candle === null) return [["K 线", "这一列没有数据"]];
  const [, open, high, low, close, vol] = candle;
  return [
    ["开 / 收", `${fmtPrice(open)} / ${fmtPrice(close)}`],
    ["高 / 低", `${fmtPrice(high)} / ${fmtPrice(low)}`],
    ["成交量", btc(vol)],
  ];
}

/** 右边界外、还没收盘的那一列。 */
function isLiveCol(view: PanoramaView, col: number): boolean {
  return col >= view.cols;
}

/** 一列覆盖的时间段："12-17 08:00 – 08:30"；还没走完的写明未收盘。 */
export function columnLabel(view: PanoramaView, col: number): string {
  const start = colToMs(col, view);
  return `${fmtDateTime(start)} – ${fmtTime(start + view.col_ms)}${isLiveCol(view, col) ? "（未收盘）" : ""}`;
}

/** 未收盘的列只有 K 线：热图与泳道要等这一列走完，不能写成「没有量」。 */
const LIVE_ONLY_CANDLE: DetailSection["rows"] = [["其余各层", "等这一列走完才有"]];

function laneRows(view: PanoramaView, col: number): DetailSection["rows"] {
  if (isLiveCol(view, col)) return LIVE_ONLY_CANDLE;
  const { lanes } = view;
  const bound = lanes.liq_lower_bound === true ? "≥ " : "";
  const liq = (value: number | null | undefined): string => {
    const text = fmtUsdM(value);
    return text === DASH ? DASH : `${bound}${text}`;
  };
  return [
    ["本列主动净量", btc(lanes.cvd_btc[col], true)],
    ["CVD（视图内累计）", btc(cumulative(lanes.cvd_btc)[col], true)],
    ["三所 OI（单边）", btc(lanes.oi_btc[col])],
    ["多头 / 空头被强平（币安+Bybit）", `${liq(lanes.liq_long_usd_m[col])} / ${liq(lanes.liq_short_usd_m[col])}`],
  ];
}

const FLOW_NAMES: Readonly<Record<"quad" | "hl", readonly string[]>> = {
  quad: ["开多", "平多", "开空", "平空"],
  hl: ["多头加仓", "多头减仓", "空头加仓", "空头减仓"],
};

function heatRows(kind: HeatKind, values: readonly number[] | null): DetailSection["rows"] {
  if (values === null) return [["本单元", "没有量"]];
  if (kind === "net") return [["净量", btc(values[0], true)]];
  if (kind === "big") {
    return [
      ["主动买 / 卖", `${btc(values[0])} / ${btc(values[1])}`],
      ["最高档位", `第 ${values[2] ?? 1} 档`],
    ];
  }
  return FLOW_NAMES[kind].map((name, index) => [name, btc(values[index])]);
}

function heatSection(input: DetailInput, col: number, price: number): DetailSection | null {
  const { heat, cells, view, step } = input;
  if (heat === null || cells === null) return null;
  const size = view.bin_usd * step.bins;
  const px = Math.floor(price / size) * size;
  const from = Math.floor(col / step.cols) * step.cols;
  const cell = cells.find((entry) => entry.col === from && entry.px === px) ?? null;
  const span = step.cols > 1 ? `（${step.cols} 列合计）` : "";
  return {
    title: `${HEAT_NAME[heat]} · ${fmtLevel(px)} – ${fmtLevel(px + size)}${span}`,
    basis: HEAT_BASIS[heat],
    rows: heatRows(heat, cell?.values ?? null),
  };
}

const DIR_WORD: Readonly<Record<string, string>> = { "1": "偏多", "-1": "偏空", "0": "无方向" };

function structureSection(entry: StructureItem): DetailSection {
  const { item, category } = entry;
  const rows: (readonly [string, string])[] = [
    ["价位", fmtLevel(item.price)],
    ["类别", category.name],
  ];
  if (item.time_ms !== null) rows.push(["时间", fmtDateTime(item.time_ms)]);
  if (item.dir !== null) rows.push(["方向", DIR_WORD[String(item.dir)] ?? DASH]);
  if (item.amount_m !== null) rows.push(["名义金额", ladderAmountText(item.cat, item.amount_m)]);
  if (item.detail !== "") rows.push(["说明", item.detail]);
  return { title: item.label, basis: category.estimate ? "inferred" : null, rows: [...rows, ...item.kv] };
}

/** 价位在输出范围之外：那里没有计算，不等于「没有」。 */
function isOutside(price: number, center: number | null, rangePct: number): boolean {
  return center !== null && Math.abs(price / center - 1) * 100 > rangePct;
}

function outsideRows(rangePct: number): DetailSection["rows"] {
  return [["本价位", `超出计算范围（现价 ±${rangePct}%）`]];
}

/** 没有对应价位时的说明：先分清是没算到这里，还是算了但没有。 */
function missingRow(price: number, center: number | null, rangePct: number, inside: string): DetailSection["rows"] {
  return isOutside(price, center, rangePct) ? outsideRows(rangePct) : [["本价位", inside]];
}

function liqMapSection(hl: HlPositionsBlock | null, price: number): DetailSection | null {
  const map = hl?.liq_map ?? null;
  if (map === null) return null;
  const bin = map.bins.find((row) => price >= row.px && price < row.px + map.bin_usd);
  const rows: DetailSection["rows"] =
    bin === undefined
      ? missingRow(price, hl?.price ?? null, map.range_pct, `没有名义额达到 ${fmtUsdM(map.min_pos_usd / 1e6)} 门槛的仓位`)
      : [
          ["价位", `${fmtLevel(bin.px)} – ${fmtLevel(bin.px + map.bin_usd)}`],
          ["多头 / 空头待清算", `${fmtUsdM(bin.long_usd_m)} / ${fmtUsdM(bin.short_usd_m)}`],
          ["户数", String(bin.n)],
        ];
  return { title: "HL 清算地图", basis: "measured", rows };
}

function liqEstSection(block: LiqEstBlock | null, id: LiqProfileId, price: number): DetailSection | null {
  const profile = block?.profiles.find((row) => row.id === id);
  if (profile === undefined || profile.bins.length === 0) return null;
  const binUsd = liqEstBinUsd(profile);
  const bin = profile.bins.find((row) => price >= row.px && price < row.px + binUsd);
  const band = profile.bands.find((row) => price >= row.px_lo && price <= row.px_hi);
  const strength = `${bin?.long_rel ?? 0} / ${bin?.short_rel ?? 0}`;
  const rows: (readonly [string, string])[] = [
    ...(bin === undefined && isOutside(price, block?.price ?? null, PANORAMA_CONFIG.profileRangePct)
      ? outsideRows(PANORAMA_CONFIG.profileRangePct)
      : [["多头 / 空头相对强度", strength] as const]),
  ];
  if (band !== undefined) {
    rows.push(["所在估算带", `${fmtLevel(band.px_lo)} – ${fmtLevel(band.px_hi)}${band.resonance ? " · 两档共振" : ""}`]);
    if (band.amount_m !== null) rows.push(["模型估算额", fmtUsdM(band.amount_m)]);
  }
  return { title: `清算估算带（近 ${profile.window_h} 小时开仓）`, basis: "inferred", rows };
}

function costBandSection(hl: HlPositionsBlock | null, price: number): DetailSection | null {
  const bands = hl?.cost_bands ?? null;
  if (bands === null) return null;
  const row = bands.find((entry) => price >= entry.lo && price < entry.hi);
  if (row === undefined) {
    const rows = missingRow(price, hl?.price ?? null, PANORAMA_CONFIG.profileRangePct, "没有持仓成本落在这里");
    return { title: "HL 成本带", basis: "measured", rows };
  }
  return {
    title: `HL 成本带 · ${fmtLevel(row.lo)} – ${fmtLevel(row.hi)}`,
    basis: "measured",
    rows: [
      ["多头 / 空头持仓", `${fmtUsdM(row.long_usd_m)} / ${fmtUsdM(row.short_usd_m)}`],
      ["状态", row.state_label],
      ["户数", String(row.n)],
    ],
  };
}

const SIDE_NAME = { long: "多", short: "空", unknown: "方向不明" } as const;

function batchSection(cex: CexPositionsBlock | null, price: number): DetailSection | null {
  if (cex === null) return null;
  const hits = cex.batches.flatMap((venue) =>
    liveBatches(venue)
      .filter((item) => price >= item.cost_lo && price <= item.cost_hi)
      .map((item) => ({ venue: venue.venue, item })),
  );
  if (hits.length === 0) return null;
  const { maxTipBatches } = PANORAMA_CONFIG.profile;
  const rows = hits.slice(0, maxTipBatches).map(({ venue, item }): readonly [string, string] => [
    `${venueName(venue)} ${SIDE_NAME[item.side]}`,
    `不少于 ${btc(item.size_btc)} · ${item.status_label}`,
  ]);
  const more = hits.length - rows.length;
  return {
    title: "CEX 批次成本区",
    basis: "inferred",
    rows: more > 0 ? [...rows, ["其余", `另有 ${more} 条`]] : rows,
  };
}

function present(sections: readonly (DetailSection | null)[]): readonly DetailSection[] {
  return sections.filter((section): section is DetailSection => section !== null);
}

/** 光标所在分区的全部明细。 */
export function describeCursor(input: DetailInput): readonly DetailSection[] {
  const { cursor, view, hits } = input;
  const { region, col, price } = cursor;
  if (region === "liq" && price !== null) {
    return present([liqMapSection(input.hl, price), liqEstSection(input.liqEst, input.liqProfile, price)]);
  }
  if (region === "pos" && price !== null) {
    return present([costBandSection(input.hl, price), batchSection(input.cex, price)]);
  }
  if (col === null) return [];
  const time: DetailSection = { title: columnLabel(view, col), basis: null, rows: laneRows(view, col) };
  if (region !== "main" || price === null) return [time];
  const running = isLiveCol(view, col);
  const rows = candleRows(running ? input.live : candleAt(view, col));
  return present([
    { title: columnLabel(view, col), basis: null, rows: running ? [...rows, ...LIVE_ONLY_CANDLE] : rows },
    running ? null : heatSection(input, col, price),
    hits.marker === null ? null : structureSection(hits.marker),
    hits.line === null ? null : structureSection(hits.line),
  ]);
}

/** 读屏播报用的一句话。 */
export function detailText(sections: readonly DetailSection[]): string {
  return sections.map((section) => [section.title, ...section.rows.map(([k, v]) => `${k} ${v}`)].join("，")).join("；");
}
