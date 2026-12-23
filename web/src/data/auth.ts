import { z } from "zod";

import { APP_CONFIG } from "../config.ts";
import { createLogger } from "../lib/logger.ts";
import { ApiError, apiFetch, errorFromResponse, readErrorCode } from "./http.ts";
import type { FetchFn } from "./http.ts";

const log = createLogger("data.auth");

export interface AuthDeps {
  readonly fetchFn?: FetchFn;
}

export type LoginFailure =
  | "invalid_code"
  | "expired"
  | "revoked"
  | "rate_limited"
  | "network"
  | "unknown";

export type LoginResult = { readonly ok: true } | { readonly ok: false; readonly reason: LoginFailure };

export const LOGIN_MESSAGES: Readonly<Record<LoginFailure, string>> = {
  invalid_code: "订阅码无效，请检查后重试。",
  expired: "订阅码已过期，请联系管理员续期。",
  revoked: "订阅码已被停用，请联系管理员。",
  rate_limited: "尝试过于频繁，请稍后再试。",
  network: "无法连接服务器，请检查网络后重试。",
  unknown: "登录失败，请稍后再试。",
};

const CODE_FAILURES: readonly string[] = ["invalid_code", "expired", "revoked"];
const HTTP_NO_CONTENT = 204;
const HTTP_UNAUTHORIZED = 401;
const HTTP_TOO_MANY = 429;

function fetchOptions(deps: AuthDeps): { fetchFn?: FetchFn } {
  return deps.fetchFn ? { fetchFn: deps.fetchFn } : {};
}

async function failureOf(response: Response): Promise<LoginFailure> {
  if (response.status === HTTP_TOO_MANY) return "rate_limited";
  if (response.status !== HTTP_UNAUTHORIZED) return "unknown";
  const code = await readErrorCode(response);
  return code !== null && CODE_FAILURES.includes(code) ? (code as LoginFailure) : "unknown";
}

/** 用订阅码登录。订阅码只放在请求体里，不写日志、不进 URL。 */
export async function login(code: string, deps: AuthDeps = {}): Promise<LoginResult> {
  const trimmed = code.trim();
  if (trimmed === "") return { ok: false, reason: "invalid_code" };
  try {
    const response = await apiFetch(
      APP_CONFIG.api.login,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ code: trimmed }),
      },
      { ...fetchOptions(deps), notifyUnauthorized: false },
    );
    if (response.status === HTTP_NO_CONTENT || response.ok) {
      log.info("login.ok", { status: response.status });
      return { ok: true };
    }
    const reason = await failureOf(response);
    log.warn("login.rejected", { status: response.status, reason });
    return { ok: false, reason };
  } catch (error) {
    log.warn("login.failed", { error });
    return { ok: false, reason: "network" };
  }
}

/** 退出登录。失败只记日志：本地无论如何都会回到登录页。 */
export async function logout(deps: AuthDeps = {}): Promise<void> {
  try {
    const response = await apiFetch(
      APP_CONFIG.api.logout,
      { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" },
      { ...fetchOptions(deps), notifyUnauthorized: false },
    );
    log.info("logout.done", { status: response.status });
  } catch (error) {
    log.warn("logout.failed", { error });
  }
}

export interface Me {
  readonly label: string | null;
  readonly expiresAtMs: number | null;
  readonly maxDevices: number;
  readonly activeDevices: number;
}

const MeSchema = z.object({
  label: z.string().nullable(),
  expires_at: z.union([z.string(), z.number()]).nullable(),
  max_devices: z.number(),
  active_devices: z.number(),
});

/** 小于这个值的数字时间戳按「秒」理解。 */
const SECONDS_CUTOFF = 1e11;

/** expires_at 的线上格式规格没有写死，这里兼容 ISO 字符串、毫秒与秒。 */
export function parseExpiresAt(value: string | number | null): number | null {
  if (value === null) return null;
  if (typeof value === "number") return value < SECONDS_CUTOFF ? value * 1000 : value;
  const ms = Date.parse(value);
  return Number.isNaN(ms) ? null : ms;
}

export async function fetchMe(deps: AuthDeps = {}): Promise<Me> {
  const response = await apiFetch(APP_CONFIG.api.me, { cache: "no-store" }, fetchOptions(deps));
  if (!response.ok) throw await errorFromResponse(response);
  const parsed = MeSchema.safeParse(await response.json().catch(() => null));
  if (!parsed.success) {
    log.error("me.bad_shape", { issues: parsed.error.issues.map((i) => i.path.join(".")) });
    throw new ApiError(response.status, "bad_me", "订阅信息格式不正确");
  }
  return {
    label: parsed.data.label,
    expiresAtMs: parseExpiresAt(parsed.data.expires_at),
    maxDevices: parsed.data.max_devices,
    activeDevices: parsed.data.active_devices,
  };
}

const CODE_PARAM = "code";

/**
 * 读取 `/#code=XXXX` 里的订阅码，并立刻用 replaceState 把片段从地址栏与历史记录里抹掉。
 * 片段不会发给服务器；抹掉是为了不留在浏览器历史、截图与分享链接里。
 */
export function consumeCodeFromHash(
  location: Pick<Location, "hash" | "pathname" | "search">,
  history: Pick<History, "replaceState" | "state">,
): string | null {
  const params = new URLSearchParams(location.hash.replace(/^#/, ""));
  if (!params.has(CODE_PARAM)) return null;
  const code = (params.get(CODE_PARAM) ?? "").trim();
  history.replaceState(history.state, "", `${location.pathname}${location.search}`);
  log.info("code_link.consumed", { hasCode: code !== "" });
  return code === "" ? null : code;
}
