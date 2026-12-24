import { MAX_LAYER_CELLS, parseEnvelope } from "../../../contract/index.ts";
import type { BlockName, EnvelopeByBlock, LadderBlock, PanoramaView } from "../../../contract/index.ts";

/**
 * 性能测量用的最坏样例：以契约夹具为底，把每个视图的四个热图层都填满单元上限，
 * K 线与泳道不留空，结构线、标记、清算桶都放大到远多于日常的数量。
 * 生成是确定性的，两次测量用的是同一份数据；产物仍要过 zod 校验。
 */

export const OVERLAY_BLOCKS = ["hl_positions", "liq_est", "cex_positions", "ladder", "chain_ladder", "range"] as const;
export const PERF_BLOCKS = ["panorama", ...OVERLAY_BLOCKS] as const;
export type PerfBlock = (typeof PERF_BLOCKS)[number];
export type RawEnvelopes = Readonly<Record<PerfBlock, unknown>>;
export type PerfEnvelopes = { readonly [N in PerfBlock]: EnvelopeByBlock[N] };

const LADDER_ITEMS = 60;
const LIQ_BINS = 120;
const MID_PRICE = 97_400;

/** 确定性伪随机数（0–1）：同一个种子永远得到同一串。 */
export function createRandom(seed: number): () => number {
  let state = seed;
  return () => {
    state = (state * 1_664_525 + 1_013_904_223) % 4_294_967_296;
    return state / 4_294_967_296;
  };
}

function range(count: number): readonly number[] {
  return Array.from({ length: count }, (_, index) => index);
}

type Slot = readonly [col: number, bin: number];

/** 把单元均匀铺在「列 × 价位」网格上，按 (col, bin) 升序，互不重复。 */
function slots(view: PanoramaView, center: number): readonly Slot[] {
  const perCol = Math.ceil(MAX_LAYER_CELLS / view.cols);
  const base = Math.floor(center / view.bin_usd) - Math.floor(perCol / 2);
  const all = range(view.cols).flatMap((col) => range(perCol).map((row): Slot => [col, (base + row) * view.bin_usd]));
  // 多出来的单元均匀剔除，而不是砍掉最后几列。
  return range(MAX_LAYER_CELLS).flatMap((index) => {
    const slot = all[Math.floor((index * all.length) / MAX_LAYER_CELLS)];
    return slot === undefined ? [] : [slot];
  });
}

function fullCandles(view: PanoramaView, random: () => number): PanoramaView["candles"] {
  const swing = view.bin_usd * 1.5;
  let close = MID_PRICE;
  return range(view.cols).map((col) => {
    const open = close;
    // 向中心回归，免得随机游走跑出热图所在的价位。
    close = open + (random() - 0.5) * swing * 2 + (MID_PRICE - open) * 0.1;
    const high = Math.max(open, close) + random() * swing;
    const low = Math.min(open, close) - random() * swing;
    return [view.start_ms + col * view.col_ms, open, high, low, close, 50 + random() * 900];
  });
}

function worstView(view: PanoramaView, seed: number): PanoramaView {
  const random = createRandom(seed);
  const amount = (): number => Math.round(random() ** 3 * 40_000) / 100;
  const cells = slots(view, MID_PRICE);
  const flow = () => cells.map(([col, bin]) => [col, bin, amount(), amount(), amount(), amount()] as const);
  const column = (make: () => number) => range(view.cols).map(make);
  return {
    ...view,
    candles: fullCandles(view, random),
    net: { venues_used: ["binance", "bybit", "okx"], cells: cells.map(([col, bin]) => [col, bin, amount() - amount()]) },
    quad: { unknown_pct: 12.5, cells: flow().map((cell) => [...cell]) },
    hl: { min_pos_usd: view.hl?.min_pos_usd ?? 1_000_000, cells: flow().map((cell) => [...cell]) },
    big: {
      tiers_usd: view.big?.tiers_usd ?? [100_000, 500_000, 1_000_000],
      since_ms: view.start_ms,
      cells: cells.map(([col, bin], index) => [col, bin, (index % 3) + 1, amount(), amount()]),
    },
    lanes: {
      cvd_btc: column(() => amount() - amount()),
      oi_btc: column(() => 200_000 + amount() * 20),
      liq_long_usd_m: column(() => amount() / 10),
      liq_short_usd_m: column(() => amount() / 10),
      liq_lower_bound: true,
    },
  };
}

/** 把两侧条目各复制到 60 条，价位散开、时间铺满近一小时到近七天。 */
function worstLadder(block: LadderBlock, asOfMs: number, seed: number): LadderBlock {
  const random = createRandom(seed);
  const grow = (items: LadderBlock["upcoming"], timed: boolean): LadderBlock["upcoming"] => {
    if (items.length === 0) return [];
    return range(LADDER_ITEMS).flatMap((index) => {
      const item = items[index % items.length];
      if (item === undefined) return [];
      const price = MID_PRICE + (random() - 0.5) * 6_000;
      const time = asOfMs - Math.round(random() ** 4 * 7 * 86_400_000);
      return [{ ...item, price, time_ms: timed ? time : null }];
    });
  };
  return { ...block, upcoming: grow(block.upcoming, false), past: grow(block.past, true) };
}

function worstOverlays(raw: RawEnvelopes): Omit<PerfEnvelopes, "panorama"> {
  const random = createRandom(7);
  const hl = parseEnvelope("hl_positions", raw.hl_positions);
  const liq = parseEnvelope("liq_est", raw.liq_est);
  const ladder = parseEnvelope("ladder", raw.ladder);
  const chain = parseEnvelope("chain_ladder", raw.chain_ladder);
  const prices = range(LIQ_BINS).map((index) => MID_PRICE - 100 + (index - LIQ_BINS / 2) * 250);
  const map = hl.payload.liq_map;
  const bins = prices.map((px) => ({ px, long_usd_m: random() * 40, short_usd_m: random() * 40, n: 5 }));
  const estBins = prices.map((px) => ({ px, long_rel: random() * 100, short_rel: random() * 100 }));
  return {
    hl_positions: { ...hl, payload: { ...hl.payload, liq_map: map === null ? null : { ...map, bin_usd: 250, bins } } },
    liq_est: {
      ...liq,
      payload: { ...liq.payload, profiles: liq.payload.profiles.map((row) => ({ ...row, bins: estBins })) },
    },
    cex_positions: parseEnvelope("cex_positions", raw.cex_positions),
    ladder: { ...ladder, payload: worstLadder(ladder.payload, ladder.generated_ms, 11) },
    chain_ladder: { ...chain, payload: worstLadder(chain.payload, chain.generated_ms, 13) },
    range: parseEnvelope("range", raw.range),
  };
}

export function worstCaseEnvelopes(raw: RawEnvelopes): PerfEnvelopes {
  const panorama = parseEnvelope("panorama", raw.panorama);
  const views = panorama.payload.views.map((view, index) => worstView(view, 100 + index));
  return { panorama: { ...panorama, payload: { ...panorama.payload, views } }, ...worstOverlays(raw) };
}

export function isPerfBlock(name: BlockName): name is PerfBlock {
  return (PERF_BLOCKS as readonly string[]).includes(name);
}
