import { act } from "@testing-library/react";
import { vi } from "vitest";

import { APP_CONFIG } from "../config.ts";
import type { BlockName, SentinelEvent } from "../contract/index.ts";
import { startSync } from "../data/sync.ts";
import { PREFS_KEY } from "../lib/prefs.ts";
import { blockFixture } from "./fixtures.ts";
import { FIXTURE_NOW_MS, fakeServices } from "./render.tsx";
import type { FakeOptions, FakeServices } from "./render.tsx";

/** 换成真实的同步器（只有推送通道是空的）：订阅范围、对账中这些状态与线上一致。 */
export function liveServices(options: FakeOptions = {}): FakeServices {
  const base = fakeServices(options);
  return {
    ...base,
    startSync: vi.fn(() =>
      startSync({
        store: base.blockStore,
        scope: base.syncScope,
        fallbackPollMs: APP_CONFIG.sync.fallbackPollMs,
        streamDownPollMs: APP_CONFIG.sync.streamDownPollMs,
        createStream: () => ({ start: () => undefined, stop: () => undefined }),
      }),
    ),
  };
}

type SentinelBlock = "sentinels" | "chain_sentinels";

/** 刚发生的一条注意级事件。 */
export function freshEvent(n: number, patch: Partial<SentinelEvent> = {}): SentinelEvent {
  const base = blockFixture("sentinels").payload.events[0]!;
  const id = `live${String(n).padStart(12, "0")}`;
  return { ...base, id, ts_ms: FIXTURE_NOW_MS, title: `新事件 ${n}`, severity: "warn", ...patch };
}

/** 服务端多了几条事件（排在契约夹具的事件前面）；页面要等下一次拉取才看得到。 */
export function serverAdds(services: FakeServices, block: SentinelBlock, added: readonly SentinelEvent[]): void {
  const base = blockFixture(block);
  const envelope = { ...base, payload: { ...base.payload, events: [...added, ...base.payload.events].slice(0, 40) } };
  services.replies[block] = { status: "ok", envelope, etag: `"added-${added.map((e) => e.id).join()}"` };
}

/** 页面拉一次这个块（真实环境里由推送或轮询触发；不在订阅范围内的块不会被拉）。 */
export async function pull(services: FakeServices, block: BlockName): Promise<void> {
  if (!services.syncScope.getState().includes(block)) return;
  await act(async () => {
    await services.blockStore.refresh(block);
  });
}

export function storePrefs(patch: Readonly<Record<string, unknown>>): void {
  window.localStorage.setItem(PREFS_KEY, JSON.stringify({ theme: "dark", scale: 2, ...patch }));
}
