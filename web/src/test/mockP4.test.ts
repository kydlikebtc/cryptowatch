// @vitest-environment node
import type { IncomingMessage, ServerResponse } from "node:http";

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { mockApiPlugin } from "../../mock/mockApi.ts";
import { shiftScore } from "../../mock/mockP4.ts";
import { parseEnvelope, TERMINAL_BLOCK_NAMES } from "../contract/index.ts";
import type { EnvelopeByBlock, TerminalBlockName } from "../contract/index.ts";
import { fetchBlock } from "../data/blocks.ts";
import { fetchHistoryIndex, fetchSnapshot } from "../data/history.ts";
import type { FetchFn } from "../data/http.ts";
import { blockFixture, rawFixture } from "./fixtures.ts";

/**
 * dev:mock 的 P4 部分：两个新块、疑似拐点与宏观的可用态、历史快照接口。
 * 直接驱动开发服务器中间件，再用页面自己的取数代码去读：读得出来就说明与真实接口同一套约定。
 */
const HOUR = 3_600_000;
const DAY = 24 * HOUR;
/** 2026-12-23 13:47:12 UTC：不在整点、更不在 4 小时格上。 */
const NOW = Date.UTC(2026, 11, 23, 13, 47, 12);
const SID = "sid=mock-session";

type Handler = (req: IncomingMessage, res: ServerResponse, next: () => void) => void;

function middleware(): Handler {
  const used: Handler[] = [];
  const server = {
    middlewares: { use: (handler: Handler) => used.push(handler) },
    config: { logger: { error: vi.fn() } },
  };
  const { configureServer } = mockApiPlugin();
  if (typeof configureServer !== "function") throw new Error("插件没有 configureServer");
  (configureServer as unknown as (target: typeof server) => void)(server);
  return used[0]!;
}

/** 把一次请求交给中间件，收成标准的 Response。 */
function mockFetch(cookie = SID): FetchFn {
  const handle = middleware();
  return ((url: string) =>
    new Promise<Response>((resolve, reject) => {
      let status = 0;
      let headers: Record<string, string> = {};
      const res = {
        writeHead: (code: number, given: Record<string, string>) => {
          status = code;
          headers = given;
        },
        end: (body?: string) => {
          resolve(new Response(body ?? null, { status, headers }));
        },
      };
      const req = { url, method: "GET", headers: { cookie } };
      handle(req as unknown as IncomingMessage, res as unknown as ServerResponse, () => {
        reject(new Error(`中间件没有处理 ${url}`));
      });
    })) as FetchFn;
}

type Payload<N extends TerminalBlockName> = EnvelopeByBlock[N]["payload"];

async function block<N extends TerminalBlockName>(name: N): Promise<Payload<N>> {
  const result = await fetchBlock(name, { fetchFn: mockFetch() });
  if (result.status !== "ok") throw new Error(`${name}: ${result.status}`);
  return result.envelope.payload;
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"], now: NOW });
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllEnvs();
});

describe("mock · 终端页的块", () => {
  it.each(TERMINAL_BLOCK_NAMES)("%s 平移到现在之后仍合契约", async (name) => {
    const result = await fetchBlock(name, { fetchFn: mockFetch() });
    expect(result.status).toBe("ok");
  });

  it("评分：正式值落在最近的 4 小时格上，小时预览落在整点；训练区间是绝对日期，不跟着挪", async () => {
    const score = await block("score");
    expect(score.as_of_ms).toBe(Date.UTC(2026, 11, 23, 12));
    expect(score.preview?.as_of_ms).toBe(Date.UTC(2026, 11, 23, 13));
    expect(score.history.at(-1)?.ts_ms).toBe(score.as_of_ms);
    expect(score.history.every((point) => point.ts_ms % (4 * HOUR) === 0)).toBe(true);
    expect(score.shadow?.trained?.from_ms).toBe(Date.UTC(2022, 0, 1));
    expect(Math.round((score.as_of_ms - score.disclosure.live_since_ms) / DAY)).toBe(score.disclosure.live_days);
  });

  it("评分：此刻正好是正式格时没有小时预览", async () => {
    vi.setSystemTime(Date.UTC(2026, 11, 23, 12, 30));
    const score = await block("score");
    expect(score.as_of_ms).toBe(Date.UTC(2026, 11, 23, 12));
    expect(score.preview).toBeNull();
  });

  it("疑似拐点与宏观用可用态", async () => {
    expect((await block("pivots")).suspected.models).toHaveLength(4);
    expect((await block("macro")).events.length).toBeGreaterThan(0);
  });
});

describe("mock · 历史快照", () => {
  it("可回看范围：最近 7 天；P4 的两个块从 2 天前才有", async () => {
    const index = await fetchHistoryIndex({ fetchFn: mockFetch() });
    expect(NOW - index.firstMs!).toBeGreaterThanOrEqual(7 * DAY - 60_000);
    expect(NOW - index.lastMs!).toBeLessThan(60_000);
    const first = (name: string) => index.blocks.find((span) => span.name === name)!.firstMs;
    expect(first("score")).toBeGreaterThan(first("market"));
  });

  it("每个块在过去的时刻都读得出来，时刻随之平移，价格各不相同", async () => {
    const fetchFn = mockFetch();
    const at = NOW - DAY;
    for (const name of TERMINAL_BLOCK_NAMES) {
      const result = await fetchSnapshot(name, at, { fetchFn });
      if (result.status !== "ok") throw new Error(`${name}: ${result.status}`);
      expect(result.snapshot.generatedMs, name).toBeLessThanOrEqual(at);
      expect(at - result.envelope.generated_ms, name).toBeLessThan(60_000);
    }
    const price = async (ms: number): Promise<number | null> => {
      const result = await fetchSnapshot("market", ms, { fetchFn });
      return result.status === "ok" ? result.envelope.payload.price : null;
    };
    expect(await price(at)).not.toBe(await price(at - 2 * HOUR));
    expect(await price(at)).toBe(await price(at));
  });

  it("没有快照、参数不对、超出范围、未知的块：错误代码与中继一致", async () => {
    const fetchFn = mockFetch();
    const code = async (path: string): Promise<string> => {
      const response = await fetchFn(path);
      return `${response.status} ${((await response.json()) as { error: string }).error}`;
    };
    expect(await fetchSnapshot("score", NOW - 5 * DAY, { fetchFn })).toEqual({ status: "no_snapshot" });
    expect(await fetchSnapshot("market", NOW - 20 * DAY, { fetchFn })).toEqual({ status: "no_snapshot" });
    expect(await code("/api/history/market?at=abc")).toBe("400 bad_at");
    expect(await code("/api/history/market")).toBe("400 bad_at");
    expect(await code(`/api/history/market?at=${NOW - 31 * DAY}`)).toBe("403 out_of_range");
    expect(await code(`/api/history/nope?at=${NOW}`)).toBe("404 unknown_block");
    const anonymous = await mockFetch("")(`/api/history/index`);
    expect(anonymous.status).toBe(401);
  });

  it("场景跟着 MOCK_SCENARIO：没有数据时归档为空，出错时归档不可用", async () => {
    vi.stubEnv("MOCK_SCENARIO", "no_data");
    expect(await fetchHistoryIndex({ fetchFn: mockFetch() })).toEqual({ firstMs: null, lastMs: null, blocks: [] });
    expect(await fetchSnapshot("market", NOW, { fetchFn: mockFetch() })).toEqual({ status: "no_snapshot" });
    vi.stubEnv("MOCK_SCENARIO", "error");
    await expect(fetchHistoryIndex({ fetchFn: mockFetch() })).rejects.toMatchObject({
      status: 503,
      code: "archive_unavailable",
    });
  });
});

describe("mock · 评分块平移", () => {
  it("平移后仍合契约；补算的历史与并行起点跟着正式格走，检验区间是绝对日期不动", () => {
    const delta = 33 * DAY + 5 * HOUR + 7 * 60_000 + 123;
    const raw = rawFixture("score") as { payload: unknown };
    const { payload: after } = parseEnvelope("score", { ...raw, payload: shiftScore(raw.payload, delta) });
    const before = blockFixture("score").payload;
    const step = after.as_of_ms - before.as_of_ms;
    expect(step % (4 * HOUR)).toBe(0);
    expect(after.replayed.map((point) => point.ts_ms)).toEqual(before.replayed.map((point) => point.ts_ms + step));
    expect(after.shadow_track?.since_ms).toBe((before.shadow_track?.since_ms ?? 0) + step);
    expect(after.live.evidence).toEqual(before.live.evidence);
  });
});
