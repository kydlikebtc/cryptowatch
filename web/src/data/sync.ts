import { BLOCK_NAMES } from "../contract/index.ts";
import type { BlockName } from "../contract/index.ts";
import { createLogger } from "../lib/logger.ts";
import type { BlockStore, RefreshOptions, RefreshOutcome } from "./blockStore.ts";
import type { BlockEvent, BlockStream, StreamStatus } from "./stream.ts";

const log = createLogger("data.sync");

/** 当前要同步哪些块（随页面切换而变）。 */
export interface SyncScope {
  readonly getState: () => readonly BlockName[];
  readonly subscribe: (listener: () => void) => () => void;
}

export interface SyncOptions {
  readonly store: BlockStore;
  /** 订阅范围：只拉取、轮询、响应范围内的块；范围变化时 SSE 连接保持不动。 */
  readonly scope: SyncScope;
  /** 拿不到 cadence_s 时的轮询间隔。 */
  readonly fallbackPollMs: number;
  /** 实时通道断开或不可用期间的轮询间隔上限；此时推送收不到，只能靠轮询追数据。 */
  readonly streamDownPollMs: number;
  readonly createStream: (handlers: {
    readonly onBlock: (event: BlockEvent) => void;
    readonly onStatus: (status: StreamStatus) => void;
  }) => BlockStream;
  readonly onStatus?: (status: StreamStatus) => void;
}

function isBlockName(name: string): name is BlockName {
  return (BLOCK_NAMES as readonly string[]).includes(name);
}

/**
 * 数据同步：启动时拉一遍；SSE 收到 block 事件且哈希或生成时刻有变才重新拉取；
 * SSE 正常时以各块的 cadence_s 为周期兜底轮询（有 ETag，未变化只花一个 304），
 * SSE 断开或不可用时把轮询缩短到 streamDownPollMs。
 * 订阅范围变化时：新进来的块立刻对账并开始轮询，离开的块停止轮询（数据留在 store 里，回来时先展示再对账）。
 */
class Syncer {
  private readonly options: SyncOptions;
  private readonly stream: BlockStream;
  private readonly timers = new Map<BlockName, ReturnType<typeof setTimeout>>();
  private blocks: readonly BlockName[] = [];
  private unsubscribeScope: (() => void) | null = null;
  private stopped = false;
  private streamDown = false;

  constructor(options: SyncOptions) {
    this.options = options;
    this.stream = options.createStream({
      onBlock: (event) => {
        this.onBlock(event);
      },
      onStatus: (status) => {
        this.onStatus(status);
      },
    });
  }

  start(): void {
    const { scope, fallbackPollMs, streamDownPollMs } = this.options;
    this.blocks = scope.getState();
    log.info("sync.started", { blocks: this.blocks, fallbackPollMs, streamDownPollMs });
    // 重新启动（例如退出历史回放）时存储里还留着停更前的数据，同样要先标成对账中。
    for (const name of this.blocks) this.enter(name, "initial");
    this.unsubscribeScope = scope.subscribe(() => {
      this.onScope(scope.getState());
    });
    this.stream.start();
  }

  halt(reason: string): void {
    if (this.stopped) return;
    this.stopped = true;
    log.info("sync.stopped", { reason });
    for (const timer of this.timers.values()) clearTimeout(timer);
    this.timers.clear();
    this.unsubscribeScope?.();
    this.unsubscribeScope = null;
    this.stream.stop();
  }

  /** 开始同步一个块：先拉一次，再排兜底轮询。 */
  private enter(name: BlockName, trigger: string): void {
    void this.refresh(name, trigger, { resume: true }).then(() => {
      this.schedule(name);
    });
  }

  private onScope(next: readonly BlockName[]): void {
    if (this.stopped) return;
    const previous = this.blocks;
    const added = next.filter((name) => !previous.includes(name));
    const removed = previous.filter((name) => !next.includes(name));
    this.blocks = next;
    if (added.length === 0 && removed.length === 0) return;
    log.info("sync.scope_changed", { blocks: next, added, removed });
    for (const name of removed) {
      clearTimeout(this.timers.get(name));
      this.timers.delete(name);
    }
    for (const name of added) this.enter(name, "scope");
  }

  private pollDelayMs(name: BlockName): number {
    const { store, fallbackPollMs, streamDownPollMs } = this.options;
    const envelope = store.getState()[name].envelope;
    const normal = envelope ? envelope.cadence_s * 1000 : fallbackPollMs;
    return this.streamDown ? Math.min(normal, streamDownPollMs) : normal;
  }

  private async refresh(
    name: BlockName,
    trigger: string,
    options: RefreshOptions = {},
  ): Promise<RefreshOutcome | null> {
    // 离开范围后才轮到的定时器 / 在途回调：不再发请求。
    if (this.stopped || !this.blocks.includes(name)) return null;
    const outcome = await this.options.store.refresh(name, options);
    log.debug("sync.refreshed", { name, trigger, outcome });
    if (outcome === "unauthorized") this.halt("unauthorized");
    return outcome;
  }

  private schedule(name: BlockName): void {
    if (this.stopped || !this.blocks.includes(name)) return;
    // 每个块同一时刻只留一个定时器：通道状态变化时会重排，不能与原来的那条叠加。
    clearTimeout(this.timers.get(name));
    const timer = setTimeout(() => {
      void this.refresh(name, "poll").then(() => {
        this.schedule(name);
      });
    }, this.pollDelayMs(name));
    this.timers.set(name, timer);
  }

  private refreshAll(trigger: string): void {
    for (const name of this.blocks) void this.refresh(name, trigger);
  }

  private onBlock(event: BlockEvent): void {
    const { store } = this.options;
    if (this.stopped || !isBlockName(event.name) || !this.blocks.includes(event.name)) return;
    const current = store.getState()[event.name].envelope;
    // 内容没变但重新算过（生成时刻前进）也要对账，否则页面上的数据年龄会一直涨到误报过期。
    const upToDate =
      current?.content_hash === event.content_hash && current.generated_ms >= event.generated_ms;
    if (upToDate) return;
    // 此刻在途的请求可能是在服务端换数据之前发出的，所以要求它结束后再拉一次。
    void this.refresh(event.name, "sse", { requeue: true });
  }

  private onStatus(status: StreamStatus): void {
    if (this.stopped) return;
    this.options.onStatus?.(status);
    const down = status === "reconnecting" || status === "unsupported";
    if (down && !this.streamDown) {
      // 刚断线：补拉一次，既补数据也能发现会话失效（EventSource 看不到 401）。
      this.setStreamDown(true, status);
      if (status === "reconnecting") this.refreshAll("sse_down");
    } else if (status === "open" && this.streamDown) {
      this.setStreamDown(false, status);
      this.refreshAll("sse_recovered");
    }
  }

  private setStreamDown(down: boolean, status: StreamStatus): void {
    this.streamDown = down;
    log.info("sync.poll_cadence_changed", {
      streamDown: down,
      status,
      streamDownPollMs: this.options.streamDownPollMs,
    });
    for (const name of this.blocks) this.schedule(name);
  }
}

/** 启动数据同步，返回停止函数。 */
export function startSync(options: SyncOptions): () => void {
  const syncer = new Syncer(options);
  syncer.start();
  return () => {
    syncer.halt("stopped_by_caller");
  };
}
