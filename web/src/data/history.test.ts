import { describe, expect, it, vi } from "vitest";

import { ContractError, SchemaVersionError } from "../contract/index.ts";
import { rawFixture } from "../test/fixtures.ts";
import { headerOf, jsonResponse, queuedFetch } from "../test/http.ts";
import { RateLimitedError, fetchHistoryIndex, fetchSnapshot } from "./history.ts";
import { ApiError, UnauthorizedError } from "./http.ts";

const AT = 1_797_674_500_000;

function snapshotResponse(raw: unknown, generated: number, lastSeen: number): Response {
  return jsonResponse(raw, {
    headers: { "X-Snapshot-Generated-Ms": String(generated), "X-Snapshot-Last-Seen-Ms": String(lastSeen) },
  });
}

describe("fetchSnapshot", () => {
  it("按时刻取一份快照，带回生成时刻与最后确认时刻", async () => {
    const fetchFn = queuedFetch(snapshotResponse(rawFixture("market"), 1_797_674_400_000, 1_797_674_460_000));
    const result = await fetchSnapshot("market", AT, { fetchFn });
    expect(fetchFn.mock.calls[0]![0]).toBe(`/api/history/market?at=${AT}`);
    expect(headerOf(fetchFn, 0, "Accept")).toBe("application/json");
    expect(result).toMatchObject({
      status: "ok",
      envelope: { block: "market" },
      snapshot: { generatedMs: 1_797_674_400_000, lastSeenMs: 1_797_674_460_000 },
    });
  });

  it("响应头缺失或非法时退回信封自己的生成时刻", async () => {
    const raw = rawFixture("market") as { generated_ms: number };
    const fetchFn = queuedFetch(jsonResponse(raw, { headers: { "X-Snapshot-Last-Seen-Ms": "abc" } }));
    const result = await fetchSnapshot("market", AT, { fetchFn });
    expect(result).toMatchObject({
      snapshot: { generatedMs: raw.generated_ms, lastSeenMs: raw.generated_ms },
    });
  });

  it.each(["no_snapshot", "unknown_block"])("404 %s 都算「该时刻没有快照」", async (error) => {
    const fetchFn = queuedFetch(jsonResponse({ error }, { status: 404 }));
    expect(await fetchSnapshot("market", AT, { fetchFn })).toEqual({ status: "no_snapshot" });
  });

  it("回放接口没启用（404 not_found）不能当成没有快照", async () => {
    const fetchFn = queuedFetch(jsonResponse({ error: "not_found" }, { status: 404 }));
    await expect(fetchSnapshot("market", AT, { fetchFn })).rejects.toMatchObject({
      status: 404,
      code: "not_found",
    });
  });

  it("429 带出该等多久；没有 Retry-After 时为 null", async () => {
    const fetchFn = queuedFetch(
      jsonResponse({ error: "rate_limited" }, { status: 429, headers: { "Retry-After": "7" } }),
      jsonResponse({ error: "rate_limited" }, { status: 429 }),
    );
    const first = await fetchSnapshot("market", AT, { fetchFn }).catch((e: unknown) => e);
    expect(first).toBeInstanceOf(RateLimitedError);
    expect(first).toMatchObject({ status: 429, retryAfterMs: 7000 });
    await expect(fetchSnapshot("market", AT, { fetchFn })).rejects.toMatchObject({ retryAfterMs: null });
  });

  it("其余失败：403 / 503 / 401 / 坏 JSON / 契约不符 / 版本不兼容", async () => {
    const good = rawFixture("market") as Record<string, unknown>;
    const fetchFn = queuedFetch(
      jsonResponse({ error: "out_of_range" }, { status: 403 }),
      jsonResponse({ error: "archive_unavailable" }, { status: 503 }),
      jsonResponse({ error: "unauthorized" }, { status: 401 }),
      new Response("<html>", { status: 200 }),
      jsonResponse({ ...good, payload: {} }),
      jsonResponse({ ...good, schema_version: "market-2.0" }),
    );
    const next = () => fetchSnapshot("market", AT, { fetchFn }).catch((e: unknown) => e);
    expect(await next()).toMatchObject({ status: 403, code: "out_of_range" });
    expect(await next()).toMatchObject({ status: 503, code: "archive_unavailable" });
    expect(await next()).toBeInstanceOf(UnauthorizedError);
    expect(await next()).toMatchObject({ code: "bad_json" });
    const broken = await next();
    expect(broken).toBeInstanceOf(ContractError);
    expect(broken).not.toBeInstanceOf(SchemaVersionError);
    expect(await next()).toBeInstanceOf(SchemaVersionError);
  });
});

describe("fetchHistoryIndex", () => {
  it("读取可回看的范围", async () => {
    const fetchFn = queuedFetch(
      jsonResponse({
        range: { first_ms: 1000, last_ms: 5000 },
        blocks: [{ name: "market", first_ms: 1000, last_ms: 5000, count: 3 }],
      }),
      jsonResponse({ range: { first_ms: null, last_ms: null }, blocks: [] }),
    );
    expect(await fetchHistoryIndex({ fetchFn })).toEqual({
      firstMs: 1000,
      lastMs: 5000,
      blocks: [{ name: "market", firstMs: 1000, lastMs: 5000, count: 3 }],
    });
    expect(fetchFn.mock.calls[0]![0]).toBe("/api/history/index");
    expect(await fetchHistoryIndex({ fetchFn })).toEqual({ firstMs: null, lastMs: null, blocks: [] });
  });

  it("失败与格式不对都抛 ApiError", async () => {
    const fetchFn = queuedFetch(
      jsonResponse({ error: "not_found" }, { status: 404 }),
      jsonResponse({ range: null }),
    );
    await expect(fetchHistoryIndex({ fetchFn })).rejects.toMatchObject({ status: 404, code: "not_found" });
    const bad = await fetchHistoryIndex({ fetchFn }).catch((e: unknown) => e);
    expect(bad).toBeInstanceOf(ApiError);
    expect(bad).toMatchObject({ code: "bad_index" });
  });

  it("默认走全局 fetch", async () => {
    const mock = vi.fn<typeof fetch>(() =>
      Promise.resolve(jsonResponse({ range: { first_ms: 1, last_ms: 2 }, blocks: [] })),
    );
    vi.stubGlobal("fetch", mock);
    await fetchHistoryIndex();
    expect(mock).toHaveBeenCalledTimes(1);
  });
});
