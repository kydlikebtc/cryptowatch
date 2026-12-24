/**
 * 开发用假的历史快照接口：`GET /api/history/index` 与 `GET /api/history/{块}?at=<毫秒>`。
 * 路径、响应头与错误代码同中继。没有真的归档：把夹具平移到要看的时刻，
 * 并让 market 的价格随时刻起伏，换时刻时看得出内容变了。
 */
const MINUTE_MS = 60_000;
const HOUR_MS = 60 * MINUTE_MS;
const DAY_MS = 24 * HOUR_MS;

/** 归档从多少天前开始；允许回看的上限。 */
const ARCHIVE_DAYS = 7;
const MAX_LOOKBACK_DAYS = 30;
/** 这几个块晚一些才开始归档：用来看「该时刻没有快照」。 */
const RECENT_DAYS = 2;
const RECENT_BLOCKS: ReadonlySet<string> = new Set(["score", "sentinel_stats", "chain_sentinel_stats"]);

/** 价格起伏的幅度（比例）与周期。 */
const WAVE_SHARE = 0.015;
const WAVE_MS = 8 * HOUR_MS;

export interface Snapshot {
  readonly generated_ms: number;
  readonly payload: Readonly<Record<string, unknown>>;
}

/** ok 正常；empty 归档是空的；unavailable 归档库打不开。 */
export type ArchiveState = "ok" | "empty" | "unavailable";

export interface HistorySource {
  readonly blocks: readonly string[];
  readonly nowMs: number;
  readonly state: ArchiveState;
  /** 取一个块，平移到指定的生成时刻。 */
  readonly load: (name: string, generatedMs: number) => Snapshot;
}

export interface Reply {
  readonly status: number;
  readonly body: unknown;
  readonly headers?: Readonly<Record<string, string>>;
}

function refuse(status: number, error: string): Reply {
  return { status, body: { error } };
}

/** 归档约每分钟一份：该时刻之前最近的一份生成于整分钟。 */
function floorMinute(ms: number): number {
  return ms - (ms % MINUTE_MS);
}

function firstMs(name: string, nowMs: number): number {
  return floorMinute(nowMs) - (RECENT_BLOCKS.has(name) ? RECENT_DAYS : ARCHIVE_DAYS) * DAY_MS;
}

function indexReply(source: HistorySource): Reply {
  const lastMs = floorMinute(source.nowMs);
  const names = source.state === "empty" ? [] : source.blocks;
  const blocks = names.map((name) => {
    const from = firstMs(name, source.nowMs);
    return { name, first_ms: from, last_ms: lastMs, count: (lastMs - from) / MINUTE_MS + 1 };
  });
  const range =
    blocks.length === 0
      ? { first_ms: null, last_ms: null }
      : { first_ms: Math.min(...blocks.map((block) => block.first_ms)), last_ms: lastMs };
  return { status: 200, body: { range, blocks } };
}

/** market 的价格随时刻起伏；别的块原样返回。 */
function withWave(name: string, snapshot: Snapshot): Snapshot {
  const { price } = snapshot.payload;
  if (name !== "market" || typeof price !== "number") return snapshot;
  const factor = 1 + WAVE_SHARE * Math.sin((2 * Math.PI * snapshot.generated_ms) / WAVE_MS);
  return { ...snapshot, payload: { ...snapshot.payload, price: Math.round(price * factor * 10) / 10 } };
}

function snapshotReply(name: string, rawAt: string, source: HistorySource): Reply {
  if (!source.blocks.includes(name)) return refuse(404, "unknown_block");
  if (!/^\d{1,15}$/.test(rawAt)) return refuse(400, "bad_at");
  const atMs = Number(rawAt);
  if (atMs < source.nowMs - MAX_LOOKBACK_DAYS * DAY_MS) return refuse(403, "out_of_range");
  if (source.state === "empty" || atMs < firstMs(name, source.nowMs)) return refuse(404, "no_snapshot");
  const generatedMs = floorMinute(Math.min(atMs, source.nowMs));
  const snapshot = withWave(name, source.load(name, generatedMs));
  return {
    status: 200,
    body: snapshot,
    headers: {
      "X-Snapshot-Generated-Ms": String(generatedMs),
      "X-Snapshot-Last-Seen-Ms": String(generatedMs),
    },
  };
}

/** target 是 `/api/history/` 之后的部分，可带查询串。 */
export function historyReply(target: string, source: HistorySource): Reply {
  if (source.state === "unavailable") return refuse(503, "archive_unavailable");
  const [name = "", query = ""] = target.split("?");
  if (name === "index") return indexReply(source);
  return snapshotReply(name, new URLSearchParams(query).get("at") ?? "", source);
}
