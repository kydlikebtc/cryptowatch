import { ContractError, SchemaVersionError } from "../contract/index.ts";
import { RateLimitedError } from "./history.ts";
import { ApiError } from "./http.ts";

const HTTP_FORBIDDEN = 403;
const HTTP_NOT_FOUND = 404;
const HTTP_SERVER_ERROR = 500;

/** 读取某个时刻的快照失败时：给用户的说明，以及值不值得自动重试。 */
export interface ReplayFailure {
  readonly text: string;
  /** 重试也不会变好的（版本不兼容、超出范围……）为 false。 */
  readonly retryable: boolean;
  /** 服务端要求等多久再试；没说为 null，由调用方决定。 */
  readonly retryAfterMs: number | null;
}

function permanent(text: string): ReplayFailure {
  return { text, retryable: false, retryAfterMs: null };
}

function transient(text: string, retryAfterMs: number | null = null): ReplayFailure {
  return { text, retryable: true, retryAfterMs };
}

function describeApiError(error: ApiError): ReplayFailure {
  if (error instanceof RateLimitedError) {
    return transient("读取太频繁，稍后会自动重试。", error.retryAfterMs);
  }
  if (error.status === 0) return transient("网络连接失败，稍后会自动重试。");
  if (error.code === "archive_unavailable") return transient("快照归档暂时不可用，稍后会自动重试。");
  if (error.status >= HTTP_SERVER_ERROR) {
    return transient(`服务器返回错误（${error.status} ${error.code}），稍后会自动重试。`);
  }
  if (error.status === HTTP_FORBIDDEN) return permanent("该时刻超出可回看的范围。");
  if (error.status === HTTP_NOT_FOUND) return permanent("服务器没有启用历史回放。");
  return permanent(`服务器返回错误（${error.status} ${error.code}）。`);
}

export function describeReplayFailure(error: unknown): ReplayFailure {
  if (error instanceof SchemaVersionError) {
    return permanent(`该时刻的快照版本不兼容（快照为 ${error.received}），当前页面无法显示。`);
  }
  if (error instanceof ContractError) return permanent("该时刻的快照内容与当前页面不一致，无法显示。");
  if (error instanceof ApiError) return describeApiError(error);
  return permanent("读取快照时出现未知错误。");
}
