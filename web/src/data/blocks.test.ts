import { describe, expect, it } from "vitest";

import { ContractError, SchemaVersionError } from "../contract/index.ts";
import { rawFixture } from "../test/fixtures.ts";
import { headerOf, jsonResponse, queuedFetch } from "../test/http.ts";
import { fetchBlock } from "./blocks.ts";
import { ApiError, UnauthorizedError } from "./http.ts";

const raw = rawFixture("squeeze") as { content_hash: string };
const ETAG = `"${raw.content_hash}"`;

describe("fetchBlock", () => {
  it("200：校验信封并返回 ETag", async () => {
    const fetchFn = queuedFetch(jsonResponse(raw, { headers: { ETag: ETAG } }));
    const result = await fetchBlock("squeeze", { fetchFn });
    expect(result.status).toBe("ok");
    if (result.status !== "ok") return;
    expect(result.envelope.payload.candidates).toHaveLength(16);
    expect(result.etag).toBe(ETAG);
    expect(fetchFn.mock.calls[0]![0]).toBe("/api/blocks/squeeze");
    expect(headerOf(fetchFn, 0, "If-None-Match")).toBeNull();
  });

  it("响应没带 ETag 时用 content_hash 兜底", async () => {
    const fetchFn = queuedFetch(jsonResponse(raw));
    const result = await fetchBlock("squeeze", { fetchFn });
    expect(result.status === "ok" && result.etag).toBe(ETAG);
  });

  it("带 ETag 发条件请求，304 表示未变化", async () => {
    const fetchFn = queuedFetch(jsonResponse(undefined, { status: 304 }));
    const result = await fetchBlock("squeeze", { fetchFn, etag: ETAG });
    expect(result).toEqual({ status: "not_modified", generatedMs: null });
    expect(headerOf(fetchFn, 0, "If-None-Match")).toBe(ETAG);
    expect(fetchFn.mock.calls[0]![1]?.cache).toBe("no-store");
  });

  it("503 no_data 表示计算节点还没推数据", async () => {
    const fetchFn = queuedFetch(jsonResponse({ error: "no_data" }, { status: 503 }));
    expect(await fetchBlock("core", { fetchFn })).toEqual({ status: "no_data" });
  });

  it("其它 503 仍是错误", async () => {
    const fetchFn = queuedFetch(jsonResponse({ error: "overloaded" }, { status: 503 }));
    await expect(fetchBlock("core", { fetchFn })).rejects.toMatchObject({ status: 503, code: "overloaded" });
  });

  it("401 抛 UnauthorizedError", async () => {
    const fetchFn = queuedFetch(jsonResponse({ error: "unauthorized" }, { status: 401 }));
    await expect(fetchBlock("squeeze", { fetchFn })).rejects.toBeInstanceOf(UnauthorizedError);
  });

  it("500 抛 ApiError", async () => {
    const fetchFn = queuedFetch(jsonResponse({ error: "internal" }, { status: 500 }));
    await expect(fetchBlock("squeeze", { fetchFn })).rejects.toBeInstanceOf(ApiError);
  });

  it("不符合契约的响应抛 ContractError", async () => {
    const fetchFn = queuedFetch(jsonResponse({ ...raw, payload: { nope: true } }));
    await expect(fetchBlock("squeeze", { fetchFn })).rejects.toBeInstanceOf(ContractError);
  });

  it("响应体不是 JSON 时抛 bad_json", async () => {
    const fetchFn = queuedFetch(new Response("<html>", { status: 200 }));
    await expect(fetchBlock("squeeze", { fetchFn })).rejects.toMatchObject({ code: "bad_json" });
  });

  it("304 带 X-Generated-Ms：把服务端的生成时刻带回去（内容没变但数据是新算的）", async () => {
    const fetchFn = queuedFetch(
      jsonResponse(undefined, { status: 304, headers: { "X-Generated-Ms": "1797674999000" } }),
    );
    const result = await fetchBlock("squeeze", { fetchFn, etag: ETAG });
    expect(result).toEqual({ status: "not_modified", generatedMs: 1_797_674_999_000 });
  });

  it("304 的 X-Generated-Ms 不是合法数字时按没带处理", async () => {
    const fetchFn = queuedFetch(
      jsonResponse(undefined, { status: 304, headers: { "X-Generated-Ms": "soon" } }),
    );
    expect(await fetchBlock("squeeze", { fetchFn, etag: ETAG })).toEqual({
      status: "not_modified",
      generatedMs: null,
    });
  });

  it("schema_version 主版本不认识：抛 SchemaVersionError", async () => {
    const fetchFn = queuedFetch(jsonResponse({ ...raw, schema_version: "squeeze-2.0" }));
    await expect(fetchBlock("squeeze", { fetchFn })).rejects.toBeInstanceOf(SchemaVersionError);
  });
});
