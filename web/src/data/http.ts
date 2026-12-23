import { createLogger } from "../lib/logger.ts";

const log = createLogger("data.http");

export type FetchFn = typeof fetch;

/** 接口调用失败。status=0 表示请求没发出去或没收到响应。 */
export class ApiError extends Error {
  readonly status: number;
  readonly code: string;

  constructor(status: number, code: string, message?: string) {
    super(message ?? `接口错误 ${status} ${code}`);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
  }
}

/** 未登录或会话已失效。 */
export class UnauthorizedError extends ApiError {
  constructor() {
    super(401, "unauthorized", "未登录或会话已失效");
    this.name = "UnauthorizedError";
  }
}

type UnauthorizedHandler = () => void;
let unauthorizedHandlers: readonly UnauthorizedHandler[] = [];

/** 订阅「任何接口返回 401」；返回取消订阅函数。 */
export function onUnauthorized(handler: UnauthorizedHandler): () => void {
  unauthorizedHandlers = [...unauthorizedHandlers, handler];
  return () => {
    unauthorizedHandlers = unauthorizedHandlers.filter((h) => h !== handler);
  };
}

type ServerTimeHandler = (serverMs: number) => void;
let serverTimeHandlers: readonly ServerTimeHandler[] = [];

/** 订阅「收到一个带 Date 头的响应」（用来估计本地时钟偏差）；返回取消订阅函数。 */
export function onServerTime(handler: ServerTimeHandler): () => void {
  serverTimeHandlers = [...serverTimeHandlers, handler];
  return () => {
    serverTimeHandlers = serverTimeHandlers.filter((h) => h !== handler);
  };
}

function notifyServerTime(response: Response): void {
  if (serverTimeHandlers.length === 0) return;
  const header = response.headers.get("Date");
  const serverMs = header === null ? Number.NaN : Date.parse(header);
  if (!Number.isFinite(serverMs)) return;
  for (const handler of serverTimeHandlers) handler(serverMs);
}

export interface ApiFetchOptions {
  readonly fetchFn?: FetchFn;
  /** 登录接口的 401 表示订阅码不对，不算会话失效，传 false 原样拿回响应。 */
  readonly notifyUnauthorized?: boolean;
}

const HTTP_UNAUTHORIZED = 401;

/** 同源请求的统一入口：带 Cookie、统一处理 401 与网络错误。其余状态码交给调用方。 */
export async function apiFetch(
  path: string,
  init: RequestInit = {},
  options: ApiFetchOptions = {},
): Promise<Response> {
  const fetchFn = options.fetchFn ?? globalThis.fetch;
  const headers = new Headers(init.headers);
  if (!headers.has("Accept")) headers.set("Accept", "application/json");
  let response: Response;
  try {
    response = await fetchFn(path, { ...init, headers, credentials: "same-origin" });
  } catch (error) {
    log.warn("request.network_error", { path, method: init.method ?? "GET", error });
    throw new ApiError(0, "network", "网络请求失败");
  }
  notifyServerTime(response);
  if (response.status === HTTP_UNAUTHORIZED && options.notifyUnauthorized !== false) {
    log.info("request.unauthorized", { path, handlers: unauthorizedHandlers.length });
    for (const handler of unauthorizedHandlers) handler();
    throw new UnauthorizedError();
  }
  return response;
}

/** 读取 `{error: "..."}` 形式的错误代码；读不到返回 null。 */
export async function readErrorCode(response: Response): Promise<string | null> {
  try {
    const body = (await response.json()) as { error?: unknown } | null;
    return typeof body?.error === "string" ? body.error : null;
  } catch {
    return null;
  }
}

export async function errorFromResponse(response: Response): Promise<ApiError> {
  const code = (await readErrorCode(response)) ?? `http_${response.status}`;
  return new ApiError(response.status, code);
}
