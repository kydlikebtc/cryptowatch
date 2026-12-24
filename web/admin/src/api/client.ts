import type { z } from "zod";

import { ApiError, apiFetch, errorFromResponse } from "../../../src/data/http.ts";
import { createLogger } from "../../../src/lib/logger.ts";
import { ADMIN_CONFIG } from "../config.ts";
import {
  AdminAuditSchema,
  CodesSchema,
  EditedSchema,
  ExtendedSchema,
  HealthSchema,
  IssuedCodesSchema,
  KickedSchema,
  LoginAuditSchema,
  RestoredSchema,
  RevokedSchema,
  SessionsSchema,
  VersionsSchema,
} from "./schemas.ts";
import type {
  AdminAudit,
  Codes,
  Edited,
  Health,
  IssuedCode,
  LoginAudit,
  Restored,
  Sessions,
  Versions,
} from "./schemas.ts";

const log = createLogger("admin.api");
const { api } = ADMIN_CONFIG;
const HTTP_TOO_MANY = 429;

/** 校验响应结构。日志只写路径与字段名：发码响应里有明文，绝不能把内容带进日志。 */
async function parse<S extends z.ZodType>(path: string, response: Response, schema: S): Promise<z.infer<S>> {
  if (!response.ok) {
    const error = await errorFromResponse(response);
    log.warn("request.rejected", { path, status: error.status, code: error.code });
    throw error;
  }
  const parsed = schema.safeParse(await response.json().catch(() => null));
  if (!parsed.success) {
    log.error("request.bad_shape", { path, fields: parsed.error.issues.map((i) => i.path.join(".")) });
    throw new ApiError(response.status, "bad_shape");
  }
  return parsed.data;
}

async function read<S extends z.ZodType>(path: string, schema: S): Promise<z.infer<S>> {
  return parse(path, await apiFetch(path, { cache: "no-store" }), schema);
}

function postInit(body: unknown): RequestInit {
  return {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  };
}

async function write<S extends z.ZodType>(path: string, body: unknown, schema: S): Promise<z.infer<S>> {
  const data = await parse(path, await apiFetch(path, postInit(body)), schema);
  log.info("action.done", { path });
  return data;
}

/** 登录被限速；`retryAfterS` 为 null 表示服务端没说要等多久。 */
export class RateLimitedError extends ApiError {
  readonly retryAfterS: number | null;

  constructor(retryAfterS: number | null) {
    super(HTTP_TOO_MANY, "rate_limited");
    this.name = "RateLimitedError";
    this.retryAfterS = retryAfterS;
  }
}

function retryAfterS(response: Response): number | null {
  const seconds = Number(response.headers.get("Retry-After") ?? Number.NaN);
  return Number.isFinite(seconds) && seconds > 0 ? seconds : null;
}

/** 用口令换会话 Cookie。口令只放在请求体里，不写日志、不进 URL、不落本地存储。 */
export async function login(token: string): Promise<void> {
  // 这里的 401 表示口令不对，不是会话失效。
  const init = postInit({ token: token.trim() });
  const response = await apiFetch(api.login, init, { notifyUnauthorized: false });
  if (response.ok) {
    log.info("login.ok");
    return;
  }
  const error =
    response.status === HTTP_TOO_MANY
      ? new RateLimitedError(retryAfterS(response))
      : await errorFromResponse(response);
  log.warn("login.rejected", { status: error.status, code: error.code });
  throw error;
}

export async function logout(): Promise<void> {
  const response = await apiFetch(api.logout, postInit({}));
  if (!response.ok) throw await errorFromResponse(response);
  log.info("logout.done");
}

export function fetchCodes(): Promise<Codes> {
  return read(api.codes, CodesSchema);
}

export interface NewCodes {
  readonly label: string;
  readonly days: number;
  readonly devices: number;
  readonly count: number;
  readonly note: string | null;
}

export async function createCodes(input: NewCodes): Promise<readonly IssuedCode[]> {
  return (await write(api.codes, input, IssuedCodesSchema)).codes;
}

/** 吊销订阅码并踢掉它的会话；返回踢掉的会话数。 */
export async function revokeCode(id: number): Promise<number> {
  return (await write(`${api.codes}/${id}/revoke`, {}, RevokedSchema)).sessions_kicked;
}

/** 延期；返回新的到期时刻。 */
export async function extendCode(id: number, days: number): Promise<number> {
  return (await write(`${api.codes}/${id}/extend`, { days }, ExtendedSchema)).expires_ms;
}

/** 要改哪几项；没带的不改，备注给空串是清掉。 */
export interface CodeEdit {
  readonly devices?: number;
  readonly label?: string;
  readonly note?: string;
}

/** 改设备上限、标签、备注；调低上限不会立即踢人。 */
export function editCode(id: number, edit: CodeEdit): Promise<Edited> {
  return write(`${api.codes}/${id}/edit`, edit, EditedSchema);
}

/** 撤销误操作的吊销：到期日不变，被踢掉的设备要重新登录。 */
export function restoreCode(id: number): Promise<Restored> {
  return write(`${api.codes}/${id}/restore`, {}, RestoredSchema);
}

export function fetchSessions(codeId: number | null): Promise<Sessions> {
  const query = codeId === null ? "" : `?code_id=${codeId}`;
  return read(`${api.sessions}${query}`, SessionsSchema);
}

export async function kickSession(id: number): Promise<void> {
  await write(`${api.sessions}/${id}/kick`, {}, KickedSchema);
}

export function fetchLoginAudit(hours: number, codeId: number | null): Promise<LoginAudit> {
  const only = codeId === null ? "" : `&code_id=${codeId}`;
  return read(`${api.loginAudit}?hours=${hours}${only}`, LoginAuditSchema);
}

export function fetchAdminAudit(): Promise<AdminAudit> {
  return read(api.adminAudit, AdminAuditSchema);
}

export function fetchHealth(): Promise<Health> {
  return read(api.health, HealthSchema);
}

export function fetchVersions(): Promise<Versions> {
  return read(api.versions, VersionsSchema);
}
