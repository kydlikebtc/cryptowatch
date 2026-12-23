import { render } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { FakeEventSource } from "../test/fakeEventSource.ts";
import { rawFixture } from "../test/fixtures.ts";
import { jsonResponse } from "../test/http.ts";
import { usePrefs } from "./prefsContext.ts";
import { createDefaultServices, useServices } from "./servicesContext.ts";
import { useSession } from "./sessionContext.ts";

function urlOf(input: Parameters<typeof fetch>[0] | undefined): string {
  return typeof input === "string" ? input : "";
}

function stubNetwork() {
  const fetchMock = vi.fn<typeof fetch>((input) => {
    const url = urlOf(input);
    if (url.endsWith("/api/blocks/squeeze")) return Promise.resolve(jsonResponse(rawFixture("squeeze")));
    if (url.endsWith("/api/blocks/core")) return Promise.resolve(jsonResponse(rawFixture("core")));
    if (url.endsWith("/api/me")) {
      return Promise.resolve(
        jsonResponse({ label: "演示", expires_at: null, max_devices: 2, active_devices: 1 }),
      );
    }
    return Promise.resolve(jsonResponse(undefined, { status: 204 }));
  });
  vi.stubGlobal("fetch", fetchMock);
  vi.stubGlobal("EventSource", FakeEventSource);
  FakeEventSource.reset();
  return fetchMock;
}

describe("createDefaultServices", () => {
  it("startSync 拉取两个块、连上 SSE，并把通道状态写进 liveStore", async () => {
    const fetchMock = stubNetwork();
    const services = createDefaultServices();
    expect(services.liveStore.getState()).toBe("closed");
    expect(services.syncScope.getState()).toEqual([]);
    services.syncScope.setState(() => ["squeeze", "core"]);

    const stop = services.startSync();
    await vi.waitFor(() => {
      expect(services.blockStore.getState().squeeze.status).toBe("ready");
      expect(services.blockStore.getState().core.status).toBe("ready");
    });
    expect(FakeEventSource.last.url).toBe("/api/stream");
    expect(services.liveStore.getState()).toBe("connecting");
    FakeEventSource.last.emitOpen();
    expect(services.liveStore.getState()).toBe("open");

    // SSE 通知有新内容 → 带 ETag 重新拉取
    FakeEventSource.last.emit("block", { name: "squeeze", content_hash: "0".repeat(64), generated_ms: 1 });
    await vi.waitFor(() => {
      const calls = fetchMock.mock.calls.filter((c) => urlOf(c[0]).endsWith("/api/blocks/squeeze"));
      expect(calls).toHaveLength(2);
      expect(new Headers(calls[1]![1]?.headers).get("If-None-Match")).toMatch(/^"[0-9a-f]{64}"$/);
    });

    stop();
    expect(FakeEventSource.last.closed).toBe(true);
    expect(services.liveStore.getState()).toBe("closed");
  });

  it("只同步订阅范围内的块；范围为空时一个块都不拉", async () => {
    const fetchMock = stubNetwork();
    const services = createDefaultServices();
    const stop = services.startSync();
    await Promise.resolve();
    const blockCalls = () => fetchMock.mock.calls.filter((c) => urlOf(c[0]).includes("/api/blocks/"));
    expect(blockCalls()).toHaveLength(0);

    services.syncScope.setState(() => ["core"]);
    await vi.waitFor(() => {
      expect(services.blockStore.getState().core.status).toBe("ready");
    });
    expect(blockCalls().map((c) => urlOf(c[0]))).toEqual(["/api/blocks/core"]);
    expect(services.blockStore.getState().squeeze.status).toBe("idle");
    expect(FakeEventSource.instances).toHaveLength(1);
    stop();
  });

  it("auth 走真实的数据层函数", async () => {
    const fetchMock = stubNetwork();
    const services = createDefaultServices();
    expect(await services.auth.fetchMe()).toMatchObject({ label: "演示", maxDevices: 2 });
    expect(await services.auth.login("demo")).toEqual({ ok: true });
    await services.auth.logout();
    expect(fetchMock.mock.calls.map((c) => urlOf(c[0]))).toEqual([
      "/api/me",
      "/api/auth/login",
      "/api/auth/logout",
    ]);
    expect(typeof services.nowMs()).toBe("number");
  });
});

describe("服务端校时", () => {
  it("接口响应的 Date 头与 SSE 心跳都会校正 nowMs（本地时钟不准时数据年龄仍然可信）", async () => {
    vi.useFakeTimers({ now: Date.UTC(2026, 11, 17, 9, 0, 0) });
    try {
      const date = "Thu, 17 Dec 2026 10:00:00 GMT";
      vi.stubGlobal(
        "fetch",
        vi.fn<typeof fetch>(() =>
          Promise.resolve(
            jsonResponse(
              { label: "演示", expires_at: null, max_devices: 2, active_devices: 1 },
              { headers: { Date: date } },
            ),
          ),
        ),
      );
      vi.stubGlobal("EventSource", FakeEventSource);
      FakeEventSource.reset();
      const services = createDefaultServices();
      expect(services.nowMs()).toBe(Date.UTC(2026, 11, 17, 9, 0, 0));
      await services.auth.fetchMe();
      expect(services.nowMs()).toBe(Date.parse(date));

      const stop = services.startSync();
      FakeEventSource.last.emitOpen();
      FakeEventSource.last.emit("ping", { ts_ms: Date.UTC(2026, 11, 17, 9, 0, 0) + 1 });
      expect(services.nowMs()).toBe(Date.UTC(2026, 11, 17, 9, 0, 0));
      stop();
    } finally {
      vi.useRealTimers();
    }
  });
});

describe("上下文 hook 的保护", () => {
  it.each([
    ["useServices", useServices],
    ["usePrefs", usePrefs],
    ["useSession", useSession],
  ] as const)("%s 在 Provider 之外使用会直接报错", (_name, hook) => {
    function Probe() {
      hook();
      return null;
    }
    vi.spyOn(console, "error").mockImplementation(() => undefined);
    expect(() => render(<Probe />)).toThrow(/必须在/);
  });
});
