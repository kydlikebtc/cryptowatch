import { z } from "zod";

import { parseEnvelope } from "../contract/index.ts";
import type { BlockName, EnvelopeByBlock } from "../contract/index.ts";
import { createLogger } from "../lib/logger.ts";
import { ApiError, apiFetch, errorFromResponse } from "./http.ts";
import type { FetchFn } from "./http.ts";

const log = createLogger("data.history");

const HISTORY_PATH = "/api/history";
const GENERATED_HEADER = "X-Snapshot-Generated-Ms";
const LAST_SEEN_HEADER = "X-Snapshot-Last-Seen-Ms";

const HTTP_OK = 200;
const HTTP_NOT_FOUND = 404;
const HTTP_TOO_MANY = 429;

/** 这两种 404 都表示「该时刻没有这个块」；其余 404（回放没启用）要如实报出来。 */
const NO_SNAPSHOT_CODES: readonly string[] = ["no_snapshot", "unknown_block"];

/** 一份快照在归档里的两个时刻（UTC 毫秒）。 */
export interface SnapshotTimes {
  /** 这份内容最早的生成时刻。 */
  readonly generatedMs: number;
  /** 最后一次确认内容仍是这样的时刻；之后到 at 之间没有再收到过。 */
  readonly lastSeenMs: number;
}

export type FetchSnapshotResult<N extends BlockName> =
  | { readonly status: "ok"; readonly envelope: EnvelopeByBlock[N]; readonly snapshot: SnapshotTimes }
  | { readonly status: "no_snapshot" };

export type FetchSnapshotFn = <N extends BlockName>(
  name: N,
  atMs: number,
) => Promise<FetchSnapshotResult<N>>;

/** 读取太频繁被限速。retryAfterMs 是服务端给的等待时间；没给为 null。 */
export class RateLimitedError extends ApiError {
  readonly retryAfterMs: number | null;

  constructor(retryAfterMs: number | null) {
    super(HTTP_TOO_MANY, "rate_limited", "读取历史快照太频繁");
    this.name = "RateLimitedError";
    this.retryAfterMs = retryAfterMs;
  }
}

function headerNumber(response: Response, name: string): number | null {
  const raw = response.headers.get(name);
  return raw !== null && /^\d+$/.test(raw) ? Number(raw) : null;
}

async function failureOf(response: Response): Promise<ApiError> {
  if (response.status !== HTTP_TOO_MANY) return errorFromResponse(response);
  const seconds = headerNumber(response, "Retry-After");
  return new RateLimitedError(seconds === null ? null : seconds * 1000);
}

async function readJson(response: Response, what: string): Promise<unknown> {
  try {
    return (await response.json()) as unknown;
  } catch (error) {
    log.error("history.bad_json", { what, error });
    throw new ApiError(response.status, "bad_json", "历史接口的响应不是合法的 JSON");
  }
}

export interface HistoryFetchOptions {
  readonly fetchFn?: FetchFn;
}

/**
 * 取某个块在 atMs 时刻的快照（生成时刻不晚于 atMs 的最近一份）。
 * 401 抛 UnauthorizedError；429 抛 RateLimitedError；其余失败抛 ApiError；
 * 内容不符合契约抛 ContractError，主版本不兼容抛 SchemaVersionError。
 */
export async function fetchSnapshot<N extends BlockName>(
  name: N,
  atMs: number,
  options: HistoryFetchOptions = {},
): Promise<FetchSnapshotResult<N>> {
  const response = await apiFetch(`${HISTORY_PATH}/${name}?at=${atMs}`, {}, options);
  if (response.status !== HTTP_OK) {
    const failure = await failureOf(response);
    if (failure.status === HTTP_NOT_FOUND && NO_SNAPSHOT_CODES.includes(failure.code)) {
      log.info("history.no_snapshot", { name, atMs, code: failure.code });
      return { status: "no_snapshot" };
    }
    throw failure;
  }
  const envelope = parseEnvelope(name, await readJson(response, name));
  const generatedMs = headerNumber(response, GENERATED_HEADER) ?? envelope.generated_ms;
  const lastSeenMs = headerNumber(response, LAST_SEEN_HEADER) ?? generatedMs;
  return { status: "ok", envelope, snapshot: { generatedMs, lastSeenMs } };
}

const IndexSchema = z.object({
  range: z.object({ first_ms: z.number().nullable(), last_ms: z.number().nullable() }),
  blocks: z.array(
    z.object({ name: z.string(), first_ms: z.number(), last_ms: z.number(), count: z.number() }),
  ),
});

export interface HistoryBlockSpan {
  readonly name: string;
  readonly firstMs: number;
  readonly lastMs: number;
  readonly count: number;
}

export interface HistoryIndex {
  /** 可回看的最早 / 最晚时刻；归档还是空的为 null。 */
  readonly firstMs: number | null;
  readonly lastMs: number | null;
  readonly blocks: readonly HistoryBlockSpan[];
}

/** 读取可回看的范围。失败抛 ApiError。 */
export async function fetchHistoryIndex(options: HistoryFetchOptions = {}): Promise<HistoryIndex> {
  const response = await apiFetch(`${HISTORY_PATH}/index`, { cache: "no-store" }, options);
  if (response.status !== HTTP_OK) throw await failureOf(response);
  const parsed = IndexSchema.safeParse(await readJson(response, "index"));
  if (!parsed.success) {
    log.error("history.bad_index", { issues: parsed.error.issues.slice(0, 3).map((i) => i.message) });
    throw new ApiError(response.status, "bad_index", "历史范围响应的格式不对");
  }
  const { range, blocks } = parsed.data;
  return {
    firstMs: range.first_ms,
    lastMs: range.last_ms,
    blocks: blocks.map((b) => ({
      name: b.name,
      firstMs: b.first_ms,
      lastMs: b.last_ms,
      count: b.count,
    })),
  };
}
