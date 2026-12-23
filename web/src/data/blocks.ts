import { APP_CONFIG } from "../config.ts";
import { parseEnvelope } from "../contract/index.ts";
import type { BlockName, EnvelopeByBlock } from "../contract/index.ts";
import { createLogger } from "../lib/logger.ts";
import { ApiError, apiFetch, errorFromResponse, readErrorCode } from "./http.ts";
import type { FetchFn } from "./http.ts";

const log = createLogger("data.blocks");

export type FetchBlockResult<N extends BlockName> =
  | { readonly status: "ok"; readonly envelope: EnvelopeByBlock[N]; readonly etag: string }
  | {
      readonly status: "not_modified";
      /** 服务端当前这份数据的生成时刻（X-Generated-Ms）；内容没变但重新算过时它会前进。 */
      readonly generatedMs?: number | null;
    }
  | { readonly status: "no_data" };

export interface FetchBlockOptions {
  /** 上次拿到的 ETag（带引号的原样字符串）。 */
  readonly etag?: string | null;
  readonly fetchFn?: FetchFn;
}

const HTTP_OK = 200;
const HTTP_NOT_MODIFIED = 304;
const HTTP_UNAVAILABLE = 503;

const GENERATED_MS_HEADER = "X-Generated-Ms";

function readGeneratedMs(response: Response): number | null {
  const raw = response.headers.get(GENERATED_MS_HEADER);
  if (raw === null || !/^\d+$/.test(raw.trim())) return null;
  const value = Number(raw);
  return Number.isSafeInteger(value) ? value : null;
}

async function readJson(response: Response, name: BlockName): Promise<unknown> {
  try {
    return (await response.json()) as unknown;
  } catch (error) {
    log.error("block.bad_json", { name, error });
    throw new ApiError(response.status, "bad_json", "响应不是合法的 JSON");
  }
}

/**
 * 拉取一个数据块。带 ETag 做条件请求，200 的响应体经 zod 校验后才返回。
 * 401 抛 UnauthorizedError，契约不符抛 ContractError，其余失败抛 ApiError。
 */
export async function fetchBlock<N extends BlockName>(
  name: N,
  options: FetchBlockOptions = {},
): Promise<FetchBlockResult<N>> {
  const headers: Record<string, string> = options.etag ? { "If-None-Match": options.etag } : {};
  // 自己管理条件请求，绕开浏览器的 HTTP 缓存，否则 304 会被浏览器吞掉。
  const response = await apiFetch(
    `${APP_CONFIG.api.blocks}/${name}`,
    { headers, cache: "no-store" },
    options.fetchFn ? { fetchFn: options.fetchFn } : {},
  );
  if (response.status === HTTP_NOT_MODIFIED) {
    const generatedMs = readGeneratedMs(response);
    log.debug("block.not_modified", { name, generatedMs });
    return { status: "not_modified", generatedMs };
  }
  if (response.status === HTTP_UNAVAILABLE) {
    const code = await readErrorCode(response);
    if (code === "no_data") {
      log.info("block.no_data", { name });
      return { status: "no_data" };
    }
    throw new ApiError(HTTP_UNAVAILABLE, code ?? "http_503");
  }
  if (response.status !== HTTP_OK) {
    const error = await errorFromResponse(response);
    log.warn("block.http_error", { name, status: error.status, code: error.code });
    throw error;
  }
  const envelope = parseEnvelope(name, await readJson(response, name));
  const etag = response.headers.get("ETag") ?? `"${envelope.content_hash}"`;
  log.info("block.fetched", {
    name,
    content_hash: envelope.content_hash,
    generated_ms: envelope.generated_ms,
  });
  return { status: "ok", envelope, etag };
}
