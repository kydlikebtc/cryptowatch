import { describe, expect, it, vi } from "vitest";

import { headerOf, jsonResponse, queuedFetch } from "../test/http.ts";
import { consumeCodeFromHash, fetchMe, login, logout, parseExpiresAt } from "./auth.ts";
import { ApiError, UnauthorizedError, onUnauthorized } from "./http.ts";

describe("login", () => {
  it("POST JSON，204 即成功", async () => {
    const fetchFn = queuedFetch(jsonResponse(undefined, { status: 204 }));
    expect(await login("  demo-aaaa-bbbb ", { fetchFn })).toEqual({ ok: true });
    const [url, init] = fetchFn.mock.calls[0]!;
    expect(url).toBe("/api/auth/login");
    expect(init?.method).toBe("POST");
    expect(headerOf(fetchFn, 0, "Content-Type")).toBe("application/json");
    expect(init?.body).toBe(JSON.stringify({ code: "demo-aaaa-bbbb" }));
  });

  it.each(["invalid_code", "expired", "revoked"] as const)("401 %s 原样返回原因", async (reason) => {
    const handler = vi.fn();
    const off = onUnauthorized(handler);
    const fetchFn = queuedFetch(jsonResponse({ error: reason }, { status: 401 }));
    expect(await login("x", { fetchFn })).toEqual({ ok: false, reason });
    expect(handler).not.toHaveBeenCalled();
    off();
  });

  it("429 → rate_limited", async () => {
    const fetchFn = queuedFetch(jsonResponse({ error: "rate_limited" }, { status: 429 }));
    expect(await login("x", { fetchFn })).toEqual({ ok: false, reason: "rate_limited" });
  });

  it("网络失败 → network；其它状态 → unknown", async () => {
    expect(await login("x", { fetchFn: queuedFetch(new TypeError("offline")) })).toEqual({
      ok: false,
      reason: "network",
    });
    expect(await login("x", { fetchFn: queuedFetch(jsonResponse({}, { status: 500 })) })).toEqual({
      ok: false,
      reason: "unknown",
    });
    expect(
      await login("x", { fetchFn: queuedFetch(jsonResponse({ error: "weird" }, { status: 401 })) }),
    ).toEqual({ ok: false, reason: "unknown" });
  });

  it("空订阅码不发请求", async () => {
    const fetchFn = queuedFetch();
    expect(await login("   ", { fetchFn })).toEqual({ ok: false, reason: "invalid_code" });
    expect(fetchFn).not.toHaveBeenCalled();
  });
});

describe("logout", () => {
  it("POST 退出接口；失败也不抛错", async () => {
    const fetchFn = queuedFetch(jsonResponse(undefined, { status: 204 }), new TypeError("offline"));
    await logout({ fetchFn });
    expect(fetchFn.mock.calls[0]![0]).toBe("/api/auth/logout");
    expect(fetchFn.mock.calls[0]![1]?.method).toBe("POST");
    await expect(logout({ fetchFn })).resolves.toBeUndefined();
  });
});

describe("fetchMe", () => {
  it("解析订阅信息", async () => {
    const fetchFn = queuedFetch(
      jsonResponse({ label: "演示", expires_at: "2027-01-11T00:00:00Z", max_devices: 3, active_devices: 2 }),
    );
    expect(await fetchMe({ fetchFn })).toEqual({
      label: "演示",
      expiresAtMs: Date.UTC(2027, 0, 11),
      maxDevices: 3,
      activeDevices: 2,
    });
  });

  it("401 抛 UnauthorizedError；格式不对抛 ApiError", async () => {
    await expect(
      fetchMe({ fetchFn: queuedFetch(jsonResponse({ error: "unauthorized" }, { status: 401 })) }),
    ).rejects.toBeInstanceOf(UnauthorizedError);
    await expect(fetchMe({ fetchFn: queuedFetch(jsonResponse({ nope: 1 })) })).rejects.toMatchObject({
      code: "bad_me",
    });
    await expect(
      fetchMe({ fetchFn: queuedFetch(jsonResponse({ error: "internal" }, { status: 500 })) }),
    ).rejects.toBeInstanceOf(ApiError);
  });
});

describe("parseExpiresAt", () => {
  it("兼容 ISO 字符串、毫秒与秒", () => {
    const ms = Date.UTC(2027, 0, 11);
    expect(parseExpiresAt("2027-01-11T00:00:00Z")).toBe(ms);
    expect(parseExpiresAt(ms)).toBe(ms);
    expect(parseExpiresAt(ms / 1000)).toBe(ms);
    expect(parseExpiresAt(null)).toBeNull();
    expect(parseExpiresAt("not a date")).toBeNull();
  });
});

describe("consumeCodeFromHash", () => {
  function fakeEnv(hash: string) {
    const location = { hash, pathname: "/squeeze", search: "?a=1" };
    const history = { state: { k: 1 }, replaceState: vi.fn() };
    return { location, history };
  }

  it("读到订阅码后立刻清除片段", () => {
    const { location, history } = fakeEnv("#code=DEMO-AAAA-BBBB");
    expect(consumeCodeFromHash(location, history)).toBe("DEMO-AAAA-BBBB");
    expect(history.replaceState).toHaveBeenCalledWith({ k: 1 }, "", "/squeeze?a=1");
  });

  it("支持 URL 编码与多余空白", () => {
    const { location, history } = fakeEnv("#code=%20demo-aaaa-bbbb%20");
    expect(consumeCodeFromHash(location, history)).toBe("demo-aaaa-bbbb");
  });

  it("没有 code 时不动地址栏", () => {
    const { location, history } = fakeEnv("#section");
    expect(consumeCodeFromHash(location, history)).toBeNull();
    expect(history.replaceState).not.toHaveBeenCalled();
    expect(consumeCodeFromHash(fakeEnv("").location, history)).toBeNull();
  });

  it("code 为空也清除片段，但不登录", () => {
    const { location, history } = fakeEnv("#code=");
    expect(consumeCodeFromHash(location, history)).toBeNull();
    expect(history.replaceState).toHaveBeenCalledTimes(1);
  });
});
