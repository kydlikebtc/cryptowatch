import { describe, expect, it, vi } from "vitest";

import { jsonResponse, queuedFetch } from "../test/http.ts";
import { ApiError, UnauthorizedError, apiFetch, errorFromResponse, onServerTime, onUnauthorized } from "./http.ts";

describe("apiFetch", () => {
  it("带同源凭据与 Accept 头，返回原始响应", async () => {
    const fetchFn = queuedFetch(jsonResponse({ ok: true }));
    const res = await apiFetch("/api/me", {}, { fetchFn });
    expect(res.status).toBe(200);
    const [url, init] = fetchFn.mock.calls[0]!;
    expect(url).toBe("/api/me");
    expect(init?.credentials).toBe("same-origin");
    expect(new Headers(init?.headers).get("Accept")).toBe("application/json");
  });

  it("401 抛 UnauthorizedError 并通知订阅者", async () => {
    const handler = vi.fn();
    const off = onUnauthorized(handler);
    const fetchFn = queuedFetch(jsonResponse({ error: "unauthorized" }, { status: 401 }));
    await expect(apiFetch("/api/me", {}, { fetchFn })).rejects.toBeInstanceOf(UnauthorizedError);
    expect(handler).toHaveBeenCalledTimes(1);
    off();
  });

  it("取消订阅后不再通知", async () => {
    const handler = vi.fn();
    onUnauthorized(handler)();
    const fetchFn = queuedFetch(jsonResponse({}, { status: 401 }));
    await expect(apiFetch("/api/me", {}, { fetchFn })).rejects.toBeInstanceOf(UnauthorizedError);
    expect(handler).not.toHaveBeenCalled();
  });

  it("登录接口的 401 不算会话失效：原样返回响应", async () => {
    const handler = vi.fn();
    const off = onUnauthorized(handler);
    const fetchFn = queuedFetch(jsonResponse({ error: "invalid_code" }, { status: 401 }));
    const res = await apiFetch("/api/auth/login", { method: "POST" }, { fetchFn, notifyUnauthorized: false });
    expect(res.status).toBe(401);
    expect(handler).not.toHaveBeenCalled();
    off();
  });

  it("网络失败包装成 status=0 的 ApiError", async () => {
    const fetchFn = queuedFetch(new TypeError("Failed to fetch"));
    const error = await apiFetch("/api/me", {}, { fetchFn }).catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ApiError);
    expect(error).toMatchObject({ status: 0, code: "network" });
  });

  it("缺省使用全局 fetch", async () => {
    const globalFetch = queuedFetch(jsonResponse({}));
    vi.stubGlobal("fetch", globalFetch);
    await apiFetch("/api/me");
    expect(globalFetch).toHaveBeenCalledTimes(1);
  });
});

describe("onServerTime", () => {
  it("把响应 Date 头解析成毫秒通知订阅者；取消订阅后不再通知", async () => {
    const handler = vi.fn();
    const off = onServerTime(handler);
    const date = "Thu, 17 Dec 2026 10:00:00 GMT";
    await apiFetch("/api/me", {}, { fetchFn: queuedFetch(jsonResponse({}, { headers: { Date: date } })) });
    expect(handler).toHaveBeenCalledWith(Date.parse(date));
    off();
    await apiFetch("/api/me", {}, { fetchFn: queuedFetch(jsonResponse({}, { headers: { Date: date } })) });
    expect(handler).toHaveBeenCalledTimes(1);
  });

  it("没有 Date 头或解析不了时不通知", async () => {
    const handler = vi.fn();
    const off = onServerTime(handler);
    await apiFetch("/api/me", {}, { fetchFn: queuedFetch(jsonResponse({})) });
    await apiFetch("/api/me", {}, { fetchFn: queuedFetch(jsonResponse({}, { headers: { Date: "soon" } })) });
    expect(handler).not.toHaveBeenCalled();
    off();
  });
});

describe("errorFromResponse", () => {
  it("读取响应体里的 error 代码", async () => {
    const error = await errorFromResponse(jsonResponse({ error: "no_data" }, { status: 503 }));
    expect(error).toMatchObject({ status: 503, code: "no_data" });
  });

  it("响应体不是 JSON 时用 http_<状态码>", async () => {
    const error = await errorFromResponse(new Response("<html>", { status: 502 }));
    expect(error).toMatchObject({ status: 502, code: "http_502" });
  });
});
