/**
 * 开发用假中继里链上服务的各块：名字，以及把夹具时刻平移到「现在」附近的规则。
 * 平移口径与服务端回放（`python -m chain replay`）一致。只在本机开发与截图自查时使用。
 */
export const CHAIN_BLOCK_NAMES = [
  "hl_positions",
  "cex_positions",
  "liq_est",
  "panorama",
  "chain_ladder",
  "chain_sentinels",
  "chain_sentinel_stats",
] as const;
export type ChainBlockName = (typeof CHAIN_BLOCK_NAMES)[number];

export function isChainBlock(name: string): name is ChainBlockName {
  return (CHAIN_BLOCK_NAMES as readonly string[]).includes(name);
}

const HOUR_MS = 3_600_000;
/** 表示时刻的键：整体平移。其余 `_ms`（`latency_ms`、`col_ms`）是时长，不动。 */
const MOMENTS: ReadonlySet<string> = new Set(["ts_ms", "as_of_ms", "last_ok_ms", "since_ms", "time_ms", "last_try_ms"]);
/** 落在整点上的时刻：只按整小时平移。 */
const HOURS: ReadonlySet<string> = new Set(["first_ms", "status_since_ms"]);

type Row = Readonly<Record<string, unknown>>;
type CandleRow = readonly [number, ...unknown[]];

function floorTo(value: number, step: number): number {
  return Math.floor(value / step) * step;
}

/** 全景图的一个视图：列起点与 K 线按列宽的整数倍平移，否则对不齐网格。 */
function shiftView(view: Row, colMs: number, deltaMs: number): Row {
  const step = floorTo(deltaMs, colMs);
  const moved = ([openMs, ...rest]: CandleRow): CandleRow => [openMs + step, ...rest];
  const live = (view["live_candle"] ?? null) as CandleRow | null;
  return {
    ...shiftRow(view, deltaMs),
    start_ms: (view["start_ms"] as number) + step,
    candles: (view["candles"] as readonly CandleRow[]).map(moved),
    live_candle: live === null ? null : moved(live),
  };
}

function shiftRow(row: Row, deltaMs: number): Row {
  return Object.fromEntries(
    Object.entries(row).map(([key, value]) => {
      if (typeof value === "number" && MOMENTS.has(key)) return [key, value + deltaMs];
      if (typeof value === "number" && HOURS.has(key)) return [key, value + floorTo(deltaMs, HOUR_MS)];
      return [key, shiftChainPayload(value, deltaMs)];
    }),
  );
}

/** 把链上块 payload 里的全部时刻平移 deltaMs，返回新结构。 */
export function shiftChainPayload(value: unknown, deltaMs: number): unknown {
  if (Array.isArray(value)) return value.map((item) => shiftChainPayload(item, deltaMs));
  if (value === null || typeof value !== "object") return value;
  const row = value as Row;
  const colMs = row["col_ms"];
  return typeof colMs === "number" ? shiftView(row, colMs, deltaMs) : shiftRow(row, deltaMs);
}
