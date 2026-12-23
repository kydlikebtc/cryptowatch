/**
 * 开发用假中继：`pnpm dev:mock` 时挂到 vite dev server 上，返回仓库里的契约夹具。
 * 只在本机开发与截图自查时使用，不进生产构建。
 *
 * 环境变量：
 *   MOCK_SCENARIO = ok（默认）| delayed | stale | no_data | error
 *   MOCK_CHAIN    = 取值同上，只作用于链上服务的六个块；不设则跟随 MOCK_SCENARIO（用来看「只有一块」「一块过期」）
 *   MOCK_CODE     = 可登录的演示订阅码（默认 DEMO-0000-0000，纯占位，不是任何真实订阅码）
 *   MOCK_PRICE    = live（默认，每秒跳动）| frozen（只给一次，用来看「价格延迟」）| off（没有实时价）
 *   MOCK_SENTINEL_S = 每隔多少秒冒出一条新的哨兵事件（默认 20；0 关闭）。只在 ok 场景下生效。
 *
 * 历史回放（/api/history）见 mockHistory.ts：可回看最近 7 天，评分与体检两个块从 2 天前才有快照。
 */
import { readFileSync } from "node:fs";
import type { IncomingMessage, ServerResponse } from "node:http";
import { fileURLToPath } from "node:url";

import type { Plugin } from "vite";

import { CHAIN_BLOCK_NAMES, isChainBlock, shiftChainPayload } from "./mockChain.ts";
import { historyReply } from "./mockHistory.ts";
import type { ArchiveState } from "./mockHistory.ts";
import { fixtureFile, shiftScore } from "./mockP4.ts";
import { createSentinelFeed } from "./mockSentinels.ts";
import type { SentinelFeed, SentinelsPayload } from "./mockSentinels.ts";

const BLOCK_NAMES = [
  "squeeze",
  "core",
  "market",
  "score",
  "derivatives",
  "structure",
  "options",
  "ladder",
  "macro",
  "range",
  "pivots",
  "sentinel_stats",
  "sentinels",
  ...CHAIN_BLOCK_NAMES,
] as const;
type BlockName = (typeof BLOCK_NAMES)[number];

function isBlockName(name: string): name is BlockName {
  return (BLOCK_NAMES as readonly string[]).includes(name);
}
type Scenario = "ok" | "delayed" | "stale" | "no_data" | "error";

interface Envelope {
  readonly content_hash: string;
  readonly cadence_s: number;
  readonly generated_ms: number;
  readonly payload: Readonly<Record<string, unknown>>;
}

const FIXTURE_DIR = new URL("../../tests/fixtures/contract/", import.meta.url);
const SESSION_COOKIE = "sid=mock-session";
const PING_INTERVAL_MS = 20_000;
const PRICE_INTERVAL_MS = 1_000;
const DEFAULT_SENTINEL_S = 20;
/** 每条 SSE 连接多久检查一次「有没有新的模拟哨兵」。 */
const SENTINEL_CHECK_MS = 1_000;
/** 假价格每跳的最大幅度，以及相对夹具价的最大偏离（都是比例）。 */
const PRICE_STEP = 0.0004;
const PRICE_BAND = 0.012;
/** 各场景下「数据已生成多久」相对 cadence 的倍数。 */
const AGE_FACTOR: Readonly<Record<Scenario, number>> = {
  ok: 0.2,
  delayed: 2,
  stale: 4,
  no_data: 0,
  error: 0,
};

function scenario(name = ""): Scenario {
  const chain = isChainBlock(name) ? process.env["MOCK_CHAIN"] : undefined;
  const raw = chain ?? process.env["MOCK_SCENARIO"] ?? "ok";
  return raw in AGE_FACTOR ? (raw as Scenario) : "ok";
}

function demoCode(): string {
  return (process.env["MOCK_CODE"] ?? "DEMO-0000-0000").toUpperCase();
}

/** 有些块的时刻不都以 `_ms` 结尾，或要按桶边界对齐，各有自己的平移方法。 */
function shifterOf(name: BlockName): (payload: unknown, deltaMs: number) => unknown {
  if (isChainBlock(name)) return shiftChainPayload;
  return name === "score" ? shiftScore : shiftTimestamps;
}

/** atMs 是要冒充的生成时刻；不给则为「现在」减去场景对应的年龄。 */
function loadEnvelope(name: BlockName, atMs?: number): Envelope {
  const path = fileURLToPath(new URL(fixtureFile(name), FIXTURE_DIR));
  const envelope = JSON.parse(readFileSync(path, "utf8")) as Envelope;
  const ageMs = AGE_FACTOR[scenario(name)] * envelope.cadence_s * 1000;
  const generatedMs = atMs ?? Math.round(Date.now() - ageMs);
  // 夹具里的时间戳是写死的；整体平移到「现在」附近，页面上的相对时间才合理。
  // 注意：平移后 content_hash 与 payload 不再对应，仅供本地看界面用。
  const shift = shifterOf(name);
  const shifted = shift(envelope.payload, generatedMs - envelope.generated_ms);
  return { ...envelope, generated_ms: generatedMs, payload: shifted as Envelope["payload"] };
}

/** 以 `_ms` 结尾但表示时长而非时刻的字段，不能平移。 */
const DURATION_KEYS: ReadonlySet<string> = new Set(["duration_ms", "latency_ms"]);

/** 把所有以 `_ms` 结尾的时间戳字段（以及拐点候选极值的 `ms`）平移 deltaMs。 */
function shiftTimestamps(value: unknown, deltaMs: number): unknown {
  if (Array.isArray(value)) return value.map((item) => shiftTimestamps(item, deltaMs));
  if (value === null || typeof value !== "object") return value;
  return Object.fromEntries(
    Object.entries(value).map(([key, inner]) => {
      const named = key === "ms" || (key.endsWith("_ms") && !DURATION_KEYS.has(key));
      const isTimestamp = named && typeof inner === "number";
      return [key, isTimestamp ? inner + deltaMs : shiftTimestamps(inner, deltaMs)];
    }),
  );
}

let sharedFeed: SentinelFeed | null = null;

/** 模拟的新哨兵事件；从开发服务器第一次用到它的时刻开始计。 */
function sentinelFeed(): SentinelFeed {
  const seconds = Number(process.env["MOCK_SENTINEL_S"] ?? DEFAULT_SENTINEL_S);
  const intervalMs = scenario() === "ok" && Number.isFinite(seconds) ? seconds * 1000 : 0;
  sharedFeed ??= createSentinelFeed({ startMs: Date.now(), intervalMs });
  return sharedFeed;
}

/** sentinels 块：夹具里的事件之外，再并入到此刻为止的模拟新事件；哈希随之变化。 */
function withMockSentinels(envelope: Envelope): Envelope {
  const feed = sentinelFeed();
  const nowMs = Date.now();
  const payload = feed.merge(envelope.payload as unknown as SentinelsPayload, nowMs);
  return {
    ...envelope,
    content_hash: feed.hash(envelope.content_hash, nowMs),
    payload: payload as unknown as Envelope["payload"],
  };
}

function sendJson(res: ServerResponse, status: number, body: unknown, headers = {}): void {
  res.writeHead(status, {
    "Content-Type": "application/json; charset=utf-8",
    "Cache-Control": "no-store",
    ...headers,
  });
  res.end(body === undefined ? undefined : JSON.stringify(body));
}

function isAuthed(req: IncomingMessage): boolean {
  return (req.headers.cookie ?? "").includes(SESSION_COOKIE);
}

async function readBody(req: IncomingMessage): Promise<string> {
  const chunks: Buffer[] = [];
  for await (const chunk of req) chunks.push(chunk as Buffer);
  return Buffer.concat(chunks).toString("utf8");
}

async function handleLogin(req: IncomingMessage, res: ServerResponse): Promise<void> {
  const code = parseCode(await readBody(req));
  const failure = loginFailure(code);
  if (failure !== null) {
    sendJson(res, 401, { error: failure });
    return;
  }
  res.writeHead(204, { "Set-Cookie": `${SESSION_COOKIE}; HttpOnly; SameSite=Lax; Path=/` });
  res.end();
}

function parseCode(body: string): string {
  try {
    const parsed = JSON.parse(body) as { code?: unknown };
    return typeof parsed.code === "string" ? parsed.code.replace(/\s+/g, "").toUpperCase() : "";
  } catch {
    return "";
  }
}

function loginFailure(code: string): string | null {
  if (code.startsWith("EXPIRED")) return "expired";
  if (code.startsWith("REVOKED")) return "revoked";
  return code === demoCode() ? null : "invalid_code";
}

function blockRefusal(name: string): { status: number; error: string } | null {
  if (!isBlockName(name)) return { status: 404, error: "not_found" };
  if (scenario(name) === "no_data") return { status: 503, error: "no_data" };
  if (scenario(name) === "error") return { status: 500, error: "internal" };
  return null;
}

function handleBlock(req: IncomingMessage, res: ServerResponse, name: string): void {
  const refusal = blockRefusal(name);
  if (refusal !== null || !isBlockName(name)) {
    sendJson(res, refusal?.status ?? 404, { error: refusal?.error ?? "not_found" });
    return;
  }
  const envelope = name === "sentinels" ? withMockSentinels(loadEnvelope(name)) : loadEnvelope(name);
  const etag = `"${envelope.content_hash}"`;
  // 与中继一致：200 与 304 都带生成时刻，内容没变但重新算过时页面靠它更新数据年龄。
  const headers = {
    ETag: etag,
    "Cache-Control": "no-cache",
    "X-Generated-Ms": String(envelope.generated_ms),
  };
  if (req.headers["if-none-match"] === etag) {
    res.writeHead(304, headers);
    res.end();
    return;
  }
  sendJson(res, 200, envelope, headers);
}

const ARCHIVE_STATE: Readonly<Partial<Record<Scenario, ArchiveState>>> = { no_data: "empty", error: "unavailable" };

function handleHistory(res: ServerResponse, target: string): void {
  const reply = historyReply(target, {
    blocks: BLOCK_NAMES,
    nowMs: Date.now(),
    state: ARCHIVE_STATE[scenario()] ?? "ok",
    load: (name, generatedMs) => loadEnvelope(name as BlockName, generatedMs),
  });
  sendJson(res, reply.status, reply.body, reply.headers);
}

interface Tick {
  readonly symbol: string;
  readonly price: number;
  readonly ts_ms: number;
}

type PriceMode = "live" | "frozen" | "off";

function priceMode(): PriceMode {
  const raw = process.env["MOCK_PRICE"] ?? "live";
  return raw === "frozen" || raw === "off" ? raw : "live";
}

/** 假的实时价：以夹具价为中心随机游走，所有连接共用一份。 */
function createTicker(): { current: () => Tick; next: () => Tick } {
  const path = fileURLToPath(new URL("price.tick.json", FIXTURE_DIR));
  const base = JSON.parse(readFileSync(path, "utf8")) as Tick;
  let tick: Tick = { ...base, ts_ms: Date.now() };
  return {
    current: () => tick,
    next: () => {
      const drift = (Math.random() * 2 - 1) * PRICE_STEP * base.price;
      const low = base.price * (1 - PRICE_BAND);
      const high = base.price * (1 + PRICE_BAND);
      const price = Math.round(Math.min(high, Math.max(low, tick.price + drift)) * 10) / 10;
      tick = { symbol: base.symbol, price, ts_ms: Date.now() };
      return tick;
    },
  };
}

let sharedTicker: ReturnType<typeof createTicker> | null = null;

function ticker(): ReturnType<typeof createTicker> {
  sharedTicker ??= createTicker();
  return sharedTicker;
}

function writeEvent(res: ServerResponse, event: string, data: unknown): void {
  res.write(`event: ${event}\ndata: ${JSON.stringify(data)}\n\n`);
}

/** 有新的模拟哨兵时推一条 block 事件（与中继的格式一致），页面据此立刻重新拉 sentinels 块。 */
function sentinelPusher(res: ServerResponse): () => void {
  let pushed = sentinelFeed().count(Date.now());
  return () => {
    const total = sentinelFeed().count(Date.now());
    if (total === pushed) return;
    pushed = total;
    const envelope = withMockSentinels(loadEnvelope("sentinels"));
    writeEvent(res, "block", {
      name: "sentinels",
      content_hash: envelope.content_hash,
      generated_ms: envelope.generated_ms,
    });
  };
}

function handleStream(req: IncomingMessage, res: ServerResponse): void {
  res.writeHead(200, {
    "Content-Type": "text/event-stream",
    "Cache-Control": "no-store",
    Connection: "keep-alive",
  });
  const ping = (): void => {
    writeEvent(res, "ping", { ts_ms: Date.now() });
  };
  ping();
  const mode = priceMode();
  if (mode !== "off") writeEvent(res, "price", ticker().current());
  const timers = [
    setInterval(ping, PING_INTERVAL_MS),
    setInterval(sentinelPusher(res), SENTINEL_CHECK_MS),
    ...(mode === "live"
      ? [
          setInterval(() => {
            writeEvent(res, "price", ticker().next());
          }, PRICE_INTERVAL_MS),
        ]
      : []),
  ];
  req.on("close", () => {
    for (const timer of timers) clearInterval(timer);
  });
}

function handlePrice(res: ServerResponse): void {
  if (priceMode() === "off") {
    sendJson(res, 503, { error: "no_data" });
    return;
  }
  sendJson(res, 200, ticker().current());
}

function handleMe(res: ServerResponse): void {
  const expires = new Date(Date.now() + 23 * 86_400_000).toISOString();
  sendJson(res, 200, { label: "演示订阅", expires_at: expires, max_devices: 3, active_devices: 1 });
}

async function route(req: IncomingMessage, res: ServerResponse): Promise<boolean> {
  const path = (req.url ?? "").split("?")[0] ?? "";
  if (!path.startsWith("/api/")) return false;
  if (path === "/api/auth/login" && req.method === "POST") {
    await handleLogin(req, res);
  } else if (path === "/api/auth/logout" && req.method === "POST") {
    res.writeHead(204, { "Set-Cookie": "sid=; Max-Age=0; Path=/" });
    res.end();
  } else if (!isAuthed(req)) {
    sendJson(res, 401, { error: "unauthorized" });
  } else if (path === "/api/me") {
    handleMe(res);
  } else if (path === "/api/stream") {
    handleStream(req, res);
  } else if (path === "/api/price") {
    handlePrice(res);
  } else if (path.startsWith("/api/blocks/")) {
    handleBlock(req, res, path.slice("/api/blocks/".length));
  } else if (path.startsWith("/api/history/")) {
    handleHistory(res, (req.url ?? "").slice("/api/history/".length));
  } else {
    sendJson(res, 404, { error: "not_found" });
  }
  return true;
}

export function mockApiPlugin(): Plugin {
  return {
    name: "crypto-desk-mock-api",
    apply: "serve",
    configureServer(server) {
      server.middlewares.use((req, res, next) => {
        route(req, res)
          .then((handled) => {
            if (!handled) next();
          })
          .catch((error: unknown) => {
            server.config.logger.error(`[mock-api] ${String(error)}`);
            sendJson(res, 500, { error: "mock_failure" });
          });
      });
    },
  };
}
