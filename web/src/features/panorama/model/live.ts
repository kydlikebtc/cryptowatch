import { APP_CONFIG } from "../../../config.ts";
import type { Candle, PanoramaView } from "../../../contract/index.ts";

/**
 * 最右侧那根还没收盘的 K 线：快照给出底子（已收盘的分钟条合成），实时价只推它的收盘与高低点。
 * 纯函数；热图、泳道一律不外推。
 *
 * 分钟条收盘后几十秒才入库，所以快照生成时，刚走完的一两分钟往往还不在底子里，快照也没写它盖到
 * 哪一分钟。实时价与 K 线来自同一个成交流，成交价不会越出那一分钟的高低点，因此这一列里收到过的价
 * 全部并进高低点：已经在底子里的并进去也不变，还没入库的不会在换快照时丢掉。
 */

const MINUTE_MS = 60_000;
/** 最宽的一列是 2 小时，更早的价用不上。 */
const KEEP_MS = 120 * MINUTE_MS;

/** 快照里的未收盘 K 线。 */
export interface LiveBase {
  readonly candle: Candle;
  readonly colMs: number;
  /** 快照生成的时刻。 */
  readonly asOfMs: number;
}

export interface LiveTick {
  readonly price: number;
  readonly tsMs: number;
}

interface PriceMinute {
  readonly minuteMs: number;
  readonly high: number;
  readonly low: number;
  /** 这一分钟里最后一条价。 */
  readonly last: LiveTick;
}

/** 收到过的实时价，按分钟升序记高低点与最后一条；不分视图，换周期后照样能用。 */
export type PriceTail = readonly PriceMinute[];

function minuteOf(ms: number): number {
  return Math.floor(ms / MINUTE_MS) * MINUTE_MS;
}

/** 视图没有未收盘的 K 线（列宽 1 分钟、刚跨过列边界、旧快照）时为 null：不画，也不拿实时价凭空造一根。 */
export function liveBase(view: Pick<PanoramaView, "live_candle" | "col_ms">, asOfMs: number): LiveBase | null {
  const candle = view.live_candle;
  return candle === null ? null : { candle, colMs: view.col_ms, asOfMs };
}

/** 记下一条实时价；乱序的、重复的原样返回。 */
export function extendTail(tail: PriceTail, tick: LiveTick): PriceTail {
  const { price, tsMs } = tick;
  const newest = tail.at(-1);
  if (newest !== undefined && (tsMs < newest.last.tsMs || (tsMs === newest.last.tsMs && price === newest.last.price))) {
    return tail;
  }
  const minuteMs = minuteOf(tsMs);
  if (newest?.minuteMs === minuteMs) {
    const merged = { minuteMs, high: Math.max(newest.high, price), low: Math.min(newest.low, price), last: tick };
    return [...tail.slice(0, -1), merged];
  }
  const kept = tail.filter((row) => row.minuteMs > minuteMs - KEEP_MS);
  return [...kept, { minuteMs, high: price, low: price, last: tick }];
}

/**
 * 快照的底子叠上这一列里的实时价；一条都没有就是快照原样。成交量只含已入库的分钟。
 * 收盘只认快照生成那一刻仍算实时的价：更早的（价格停过一阵）不如底子新。
 */
export function mergeLive(base: LiveBase, tail: PriceTail): Candle {
  const [openMs, open, high, low, close, vol] = base.candle;
  const minutes = tail.filter((row) => row.minuteMs >= openMs && row.minuteMs < openMs + base.colMs);
  const last = minutes.at(-1)?.last;
  if (last === undefined) return base.candle;
  const isNewer = last.tsMs >= base.asOfMs - APP_CONFIG.terminal.price.staleMs;
  return [
    openMs,
    open,
    Math.max(high, ...minutes.map((row) => row.high)),
    Math.min(low, ...minutes.map((row) => row.low)),
    isNewer ? last.price : close,
    vol,
  ];
}

function isSameCandle(a: Candle | null, b: Candle | null): boolean {
  return a === b || (a !== null && b !== null && a.every((value, index) => value === b[index]));
}

/**
 * 反复读当前这一根：数值没变就给回同一个对象，所以同价重复推送、或价格已经走到下一列时不会触发重绘。
 */
export function createLiveReader(base: LiveBase | null, readTail: () => PriceTail): () => Candle | null {
  let seen: Candle | null = null;
  return () => {
    const next = base === null ? null : mergeLive(base, readTail());
    if (!isSameCandle(seen, next)) seen = next;
    return seen;
  };
}
