import { z } from "zod";

import { PriceTickSchema } from "../contract/index.ts";
import type { PriceTick } from "../contract/index.ts";
import { createLogger } from "../lib/logger.ts";

const log = createLogger("data.stream");

export const BlockEventSchema = z.object({
  name: z.string().min(1),
  content_hash: z.string().min(1),
  generated_ms: z.number(),
});
export type BlockEvent = z.infer<typeof BlockEventSchema>;

const PingEventSchema = z.object({ ts_ms: z.number().int().nonnegative() });

/** `paused` 不由通道自己给出：历史回放期间主动停掉实时推送时由回放那一层给。 */
export type StreamStatus = "connecting" | "open" | "reconnecting" | "closed" | "unsupported" | "paused";

export interface BackoffConfig {
  readonly baseMs: number;
  readonly maxMs: number;
  /** 抖动比例：实际延迟 = 基础延迟 ×（1 + jitter × 随机数）。 */
  readonly jitter: number;
}

/** 我们用到的 EventSource 子集，方便测试替身实现。 */
export interface EventSourceLike {
  onopen: ((event: Event) => void) | null;
  onerror: ((event: Event) => void) | null;
  addEventListener(type: string, listener: (event: MessageEvent<string>) => void): void;
  close(): void;
}

export interface BlockStreamOptions {
  readonly url: string;
  readonly onBlock: (event: BlockEvent) => void;
  readonly onStatus: (status: StreamStatus) => void;
  /** 服务端心跳里带的服务端时刻（毫秒），用来校正本地时钟。 */
  readonly onPing?: (serverMs: number) => void;
  /** 实时价（`price` 事件）。高频，不记日志。 */
  readonly onPrice?: (tick: PriceTick) => void;
  readonly backoff: BackoffConfig;
  readonly eventSourceFactory?: (url: string) => EventSourceLike;
  readonly random?: () => number;
}

export interface BlockStream {
  readonly start: () => void;
  readonly stop: () => void;
}

/** 第 attempt 次重连（从 0 起）前要等多久。 */
export function backoffDelay(attempt: number, config: BackoffConfig, random: number): number {
  const base = Math.min(config.maxMs, config.baseMs * 2 ** Math.min(attempt, 30));
  return Math.round(base * (1 + config.jitter * random));
}

function parseJson<T>(schema: z.ZodType<T>, data: string): T | null {
  try {
    const result = schema.safeParse(JSON.parse(data));
    return result.success ? result.data : null;
  } catch {
    return null;
  }
}

/**
 * SSE 订阅：把 `block`、`price` 事件交给调用方；断线后指数退避重连。
 * EventSource 拿不到 HTTP 状态码，401 由调用方在断线时补拉数据来发现。
 */
class ReconnectingStream {
  private readonly options: BlockStreamOptions;
  private readonly factory: (url: string) => EventSourceLike;
  private readonly random: () => number;
  private source: EventSourceLike | null = null;
  private timer: ReturnType<typeof setTimeout> | null = null;
  private attempt = 0;
  private running = false;

  constructor(options: BlockStreamOptions) {
    this.options = options;
    this.factory = options.eventSourceFactory ?? ((url: string) => new EventSource(url));
    this.random = options.random ?? Math.random;
  }

  start(): void {
    if (this.running) return;
    this.running = true;
    this.attempt = 0;
    this.connect();
  }

  stop(): void {
    const wasRunning = this.running;
    this.running = false;
    if (this.timer !== null) clearTimeout(this.timer);
    this.timer = null;
    this.source?.close();
    this.source = null;
    if (wasRunning) this.options.onStatus("closed");
  }

  private connect(): void {
    this.timer = null;
    if (!this.running) return;
    this.options.onStatus("connecting");
    try {
      this.source = this.factory(this.options.url);
    } catch (error) {
      log.warn("stream.unsupported", { error });
      this.running = false;
      this.options.onStatus("unsupported");
      return;
    }
    this.attach(this.source);
  }

  private attach(es: EventSourceLike): void {
    es.onopen = () => {
      if (this.source !== es) return;
      this.attempt = 0;
      log.info("stream.open", { url: this.options.url });
      this.options.onStatus("open");
    };
    es.onerror = () => {
      if (this.source !== es) return;
      es.close();
      this.source = null;
      this.scheduleReconnect();
    };
    es.addEventListener("block", (event) => {
      if (this.source === es) this.handleBlock(event.data);
    });
    es.addEventListener("price", (event) => {
      if (this.source !== es || !this.options.onPrice) return;
      const tick = parseJson(PriceTickSchema, event.data);
      if (tick) this.options.onPrice(tick);
      else log.warn("stream.bad_price", { data: event.data.slice(0, 200) });
    });
    es.addEventListener("ping", (event) => {
      if (this.source !== es) return;
      const ping = parseJson(PingEventSchema, event.data);
      if (ping) this.options.onPing?.(ping.ts_ms);
    });
  }

  private handleBlock(data: string): void {
    const parsed = parseJson(BlockEventSchema, data);
    if (!parsed) {
      log.warn("stream.bad_event", { data: data.slice(0, 200) });
      return;
    }
    log.debug("stream.block", { ...parsed });
    this.options.onBlock(parsed);
  }

  private scheduleReconnect(): void {
    const delayMs = backoffDelay(this.attempt, this.options.backoff, this.random());
    log.warn("stream.reconnect_scheduled", { attempt: this.attempt, delayMs });
    this.attempt += 1;
    this.options.onStatus("reconnecting");
    this.timer = setTimeout(() => {
      this.connect();
    }, delayMs);
  }
}

export function createBlockStream(options: BlockStreamOptions): BlockStream {
  const stream = new ReconnectingStream(options);
  return {
    start: () => {
      stream.start();
    },
    stop: () => {
      stream.stop();
    },
  };
}
