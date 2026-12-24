import { describe, expect, it, vi } from "vitest";

import { ContractError, SchemaVersionError } from "../contract/index.ts";
import { coreFixture, squeezeFixture } from "../test/fixtures.ts";
import type { FetchBlockResult } from "./blocks.ts";
import { createBlockStore } from "./blockStore.ts";
import type { FetchBlockFn } from "./blockStore.ts";
import { ApiError, UnauthorizedError } from "./http.ts";

const squeeze = squeezeFixture();
const ETAG = `"${squeeze.content_hash}"`;
const okSqueeze: FetchBlockResult<"squeeze"> = { status: "ok", envelope: squeeze, etag: ETAG };

function setup(...results: (FetchBlockResult<"squeeze"> | Error)[]) {
  const fetchBlockFn = vi.fn();
  for (const r of results) {
    if (r instanceof Error) fetchBlockFn.mockRejectedValueOnce(r);
    else fetchBlockFn.mockResolvedValueOnce(r);
  }
  let now = 1000;
  const store = createBlockStore({
    fetchBlockFn: fetchBlockFn as unknown as FetchBlockFn,
    nowMs: () => now,
  });
  return {
    store,
    fetchBlockFn,
    tick: (ms: number) => {
      now += ms;
    },
  };
}

describe("createBlockStore", () => {
  it("初始为 idle", () => {
    const { store } = setup();
    expect(store.getState().squeeze).toEqual({
      status: "idle",
      envelope: null,
      error: null,
      fetchedAtMs: null,
      refreshing: false,
    });
  });

  it("首次拉取：loading → ready", async () => {
    const { store, fetchBlockFn } = setup(okSqueeze);
    const seen: string[] = [];
    store.subscribe(() => seen.push(store.getState().squeeze.status));
    const outcome = await store.refresh("squeeze");
    expect(outcome).toBe("updated");
    expect(seen).toEqual(["loading", "ready"]);
    const state = store.getState().squeeze;
    expect(state.envelope).toBe(squeeze);
    expect(state.fetchedAtMs).toBe(1000);
    expect(state.refreshing).toBe(false);
    expect(fetchBlockFn).toHaveBeenCalledWith("squeeze", { etag: null });
    expect(store.getState().core.status).toBe("idle");
  });

  it("再次拉取带上 ETag；304 保留数据并刷新对账时间", async () => {
    const { store, fetchBlockFn, tick } = setup(okSqueeze, { status: "not_modified" });
    await store.refresh("squeeze");
    tick(500);
    const outcome = await store.refresh("squeeze");
    expect(outcome).toBe("unchanged");
    expect(fetchBlockFn).toHaveBeenLastCalledWith("squeeze", { etag: ETAG });
    expect(store.getState().squeeze).toMatchObject({ status: "ready", envelope: squeeze, fetchedAtMs: 1500 });
  });

  it("no_data：清空数据并进入 no_data 状态", async () => {
    const { store } = setup(okSqueeze, { status: "no_data" });
    await store.refresh("squeeze");
    expect(await store.refresh("squeeze")).toBe("no_data");
    expect(store.getState().squeeze).toMatchObject({ status: "no_data", envelope: null });
  });

  it("没有数据时出错：进入 error 状态并给出中文说明", async () => {
    const { store } = setup(new ApiError(500, "internal", "boom"));
    expect(await store.refresh("squeeze")).toBe("error");
    const state = store.getState().squeeze;
    expect(state.status).toBe("error");
    expect(state.error).toContain("500");
  });

  it("已有数据时出错：保留旧数据，只记下错误", async () => {
    const { store } = setup(okSqueeze, new ApiError(0, "network", "offline"));
    await store.refresh("squeeze");
    expect(await store.refresh("squeeze")).toBe("error");
    const state = store.getState().squeeze;
    expect(state.status).toBe("ready");
    expect(state.envelope).toBe(squeeze);
    expect(state.error).toContain("网络");
  });

  it("契约不符有专门的说明", async () => {
    const { store } = setup(new ContractError("squeeze", ["payload.run: Required"]));
    await store.refresh("squeeze");
    expect(store.getState().squeeze.error).toContain("格式");
  });

  it("401：返回 unauthorized，不把状态卡在 loading", async () => {
    const { store } = setup(new UnauthorizedError());
    expect(await store.refresh("squeeze")).toBe("unauthorized");
    expect(store.getState().squeeze).toMatchObject({ status: "idle", refreshing: false });
  });

  it("同一个块的并发刷新只发一次请求", async () => {
    const { store, fetchBlockFn } = setup(okSqueeze);
    const [a, b] = await Promise.all([store.refresh("squeeze"), store.refresh("squeeze")]);
    expect(fetchBlockFn).toHaveBeenCalledTimes(1);
    expect(a).toBe("updated");
    expect(b).toBe("updated");
  });

  it("两个块互不影响；reset 回到初始状态", async () => {
    const fetchBlockFn = vi
      .fn()
      .mockResolvedValueOnce({ status: "ok", envelope: coreFixture(), etag: '"x"' });
    const store = createBlockStore({ fetchBlockFn: fetchBlockFn as unknown as FetchBlockFn, nowMs: () => 1 });
    await store.refresh("core");
    expect(store.getState().core.status).toBe("ready");
    expect(store.getState().squeeze.status).toBe("idle");
    store.reset();
    expect(store.getState().core.status).toBe("idle");
  });

  it("304 带更新的生成时刻：内容不变但 generated_ms 跟着前进（否则会误报数据过期）", async () => {
    const newer = squeeze.generated_ms + 600_000;
    const { store } = setup(okSqueeze, { status: "not_modified", generatedMs: newer });
    await store.refresh("squeeze");
    expect(await store.refresh("squeeze")).toBe("unchanged");
    const envelope = store.getState().squeeze.envelope!;
    expect(envelope.generated_ms).toBe(newer);
    expect(envelope.payload).toBe(squeeze.payload);
    expect(envelope.content_hash).toBe(squeeze.content_hash);
  });

  it("304 带更旧或缺失的生成时刻：不改动信封", async () => {
    const { store } = setup(
      okSqueeze,
      { status: "not_modified", generatedMs: squeeze.generated_ms - 1 },
      { status: "not_modified", generatedMs: null },
    );
    await store.refresh("squeeze");
    await store.refresh("squeeze");
    expect(store.getState().squeeze.envelope).toBe(squeeze);
    await store.refresh("squeeze");
    expect(store.getState().squeeze.envelope).toBe(squeeze);
  });

  it("requeue：在途请求结束后立刻再拉一次（在途的那次可能拿到的是旧数据）", async () => {
    let release: (value: FetchBlockResult<"squeeze">) => void = () => undefined;
    const fetchBlockFn = vi
      .fn()
      .mockReturnValueOnce(new Promise<FetchBlockResult<"squeeze">>((resolve) => (release = resolve)))
      .mockResolvedValueOnce({ status: "not_modified", generatedMs: null });
    const store = createBlockStore({ fetchBlockFn: fetchBlockFn as unknown as FetchBlockFn, nowMs: () => 1 });
    const first = store.refresh("squeeze");
    const queuedA = store.refresh("squeeze", { requeue: true });
    const queuedB = store.refresh("squeeze", { requeue: true });
    expect(fetchBlockFn).toHaveBeenCalledTimes(1);
    release(okSqueeze);
    expect(await first).toBe("updated");
    expect(await queuedA).toBe("unchanged");
    expect(await queuedB).toBe("unchanged");
    expect(fetchBlockFn).toHaveBeenCalledTimes(2);
    expect(fetchBlockFn).toHaveBeenLastCalledWith("squeeze", { etag: ETAG });
  });

  it("没有在途请求时 requeue 与普通刷新一样只发一次", async () => {
    const { store, fetchBlockFn } = setup(okSqueeze);
    expect(await store.refresh("squeeze", { requeue: true })).toBe("updated");
    expect(fetchBlockFn).toHaveBeenCalledTimes(1);
  });

  it("版本不兼容有专门的说明", async () => {
    const { store } = setup(new SchemaVersionError("squeeze", "squeeze-2.0", [1]));
    await store.refresh("squeeze");
    expect(store.getState().squeeze.error).toContain("版本不兼容");
  });

  it("resume：重新进入订阅范围时保留旧数据，但状态回到 loading，对账后恢复 ready", async () => {
    const { store } = setup(okSqueeze, { status: "not_modified" });
    await store.refresh("squeeze");
    const seen: string[] = [];
    store.subscribe(() => seen.push(store.getState().squeeze.status));
    const outcome = await store.refresh("squeeze", { resume: true });
    expect(outcome).toBe("unchanged");
    expect(seen).toEqual(["loading", "ready"]);
    expect(store.getState().squeeze.envelope).toBe(squeeze);
  });

  it("resume 时已有请求在途：不另发请求，但同样先回到 loading", async () => {
    const { store, fetchBlockFn } = setup(okSqueeze, { status: "not_modified" });
    await store.refresh("squeeze");
    const pending = store.refresh("squeeze");
    expect(store.getState().squeeze.status).toBe("ready");
    const resumed = store.refresh("squeeze", { resume: true });
    expect(store.getState().squeeze.status).toBe("loading");
    expect(await Promise.all([pending, resumed])).toEqual(["unchanged", "unchanged"]);
    expect(store.getState().squeeze.status).toBe("ready");
    expect(fetchBlockFn).toHaveBeenCalledTimes(2);
  });

  it("resume 时对账失败：回到 ready 并记下错误（旧数据照常参与延迟判断）", async () => {
    const { store } = setup(okSqueeze, new ApiError(0, "network"));
    await store.refresh("squeeze");
    expect(await store.refresh("squeeze", { resume: true })).toBe("error");
    expect(store.getState().squeeze).toMatchObject({ status: "ready", envelope: squeeze });
    expect(store.getState().squeeze.error).toContain("网络连接失败");
  });
});
