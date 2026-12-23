import { vi } from "vitest";

import { jsonResponse } from "../../../src/test/http.ts";
import * as samples from "./samples.ts";

export interface Call {
  /** 形如 "POST /admin/api/codes"，不带查询串。 */
  readonly route: string;
  readonly url: string;
  readonly body: unknown;
  readonly headers: Headers;
}

export type Handler = (call: Call) => Response | Promise<Response>;
export type Routes = Readonly<Record<string, Handler>>;

export interface FakeServer {
  readonly calls: readonly Call[];
  /** 某个路由被请求过的全部记录。 */
  to(route: string): readonly Call[];
  /** 中途替换某个路由的应答。 */
  on(route: string, handler: Handler): void;
}

const DEFAULTS: Routes = {
  "GET /admin/api/codes": () => jsonResponse(samples.codes()),
  "GET /admin/api/sessions": () => jsonResponse(samples.sessions()),
  "GET /admin/api/audit/logins": () => jsonResponse(samples.loginAudit()),
  "GET /admin/api/audit/admin": () => jsonResponse(samples.adminAudit()),
  "GET /admin/api/health": () => jsonResponse(samples.health()),
  "GET /admin/api/versions": () => jsonResponse(samples.versions()),
};

function urlOf(input: RequestInfo | URL): URL {
  const raw = input instanceof Request ? input.url : String(input);
  return new URL(raw, "http://127.0.0.1:8082");
}

function toCall(input: RequestInfo | URL, init: RequestInit | undefined): Call {
  const url = urlOf(input);
  const body = typeof init?.body === "string" ? (JSON.parse(init.body) as unknown) : null;
  return {
    route: `${init?.method ?? "GET"} ${url.pathname}`,
    url: `${url.pathname}${url.search}`,
    body,
    headers: new Headers(init?.headers),
  };
}

/** 装一个按「方法 路径」应答的假服务端；没登记的路由直接让用例失败。 */
export function installServer(overrides: Routes = {}): FakeServer {
  const routes = new Map(Object.entries({ ...DEFAULTS, ...overrides }));
  const calls: Call[] = [];
  const fakeFetch = vi.fn<typeof fetch>(async (input, init) => {
    const call = toCall(input, init);
    calls.push(call);
    const handler = routes.get(call.route);
    if (!handler) throw new Error(`没有登记的请求: ${call.route}`);
    return handler(call);
  });
  vi.stubGlobal("fetch", fakeFetch);
  return {
    calls,
    to: (route) => calls.filter((call) => call.route === route),
    on: (route, handler) => {
      routes.set(route, handler);
    },
  };
}

export function errorResponse(status: number, error: string, headers?: Record<string, string>): Response {
  return jsonResponse({ error }, { status, ...(headers ? { headers } : {}) });
}

/** 浏览器存储里的全部内容，用来断言没有把口令或明文落下来。 */
export function storageDump(): string {
  const dump = (storage: Storage): string[] =>
    Array.from({ length: storage.length }, (_, i) => storage.key(i) ?? "").map(
      (key) => `${key}=${storage.getItem(key) ?? ""}`,
    );
  return [...dump(window.localStorage), ...dump(window.sessionStorage)].join("\n");
}
