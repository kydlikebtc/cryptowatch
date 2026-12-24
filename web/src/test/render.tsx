import { render } from "@testing-library/react";
import type { RenderResult } from "@testing-library/react";
import { isValidElement } from "react";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router";
import { vi } from "vitest";

import { AppAlerts } from "../app/AppAlerts.tsx";
import { AppRoutes } from "../app/AppRoutes.tsx";
import { PrefsProvider } from "../app/PrefsProvider.tsx";
import { ServicesContext } from "../app/servicesContext.ts";
import type { AppServices } from "../app/servicesContext.ts";
import { SessionProvider } from "../app/SessionProvider.tsx";
import { BLOCK_NAMES } from "../contract/index.ts";
import type { AnyEnvelope, BlockName, EnvelopeByBlock, PriceTick } from "../contract/index.ts";
import type { Me } from "../data/auth.ts";
import type { FetchBlockResult } from "../data/blocks.ts";
import { createBlockStore } from "../data/blockStore.ts";
import type { FetchBlockFn } from "../data/blockStore.ts";
import { UnauthorizedError } from "../data/http.ts";
import { createPriceStore } from "../data/price.ts";
import type { StreamStatus } from "../data/stream.ts";
import { createStore } from "../lib/store.ts";
import { blockFixture } from "./fixtures.ts";

export const FIXTURE_NOW_MS = 1_797_674_400_000 + 60_000;

export const DEMO_ME: Me = {
  label: "演示订阅",
  expiresAtMs: Date.UTC(2027, 0, 11, 12),
  maxDevices: 3,
  activeDevices: 2,
};

type BlockReply = FetchBlockResult<BlockName> | Error;

/** 每个块可以给：信封（成功）、null（503 no_data）、错误、或现成的应答；不给则用契约夹具。 */
export type BlockOptions = { readonly [N in BlockName]?: EnvelopeByBlock[N] | BlockReply | null };

export interface FakeOptions extends BlockOptions {
  /** 已登录（fetchMe 成功）还是未登录（fetchMe 抛 401）。 */
  readonly authed?: boolean;
  readonly nowMs?: number;
  readonly live?: StreamStatus;
  /** 预置的实时价；不给则价格为空。 */
  readonly price?: PriceTick | null;
}

function toReply(value: AnyEnvelope | BlockReply | null | undefined, fallback: () => AnyEnvelope): BlockReply {
  if (value === null) return { status: "no_data" };
  const envelope = value ?? fallback();
  if (envelope instanceof Error || "status" in envelope) return envelope;
  return { status: "ok", envelope, etag: `"${envelope.content_hash}"` };
}

export interface FakeServices extends AppServices {
  readonly setAuthed: (authed: boolean) => void;
  readonly replies: Record<BlockName, BlockReply>;
  /** 可在测试里推进的「当前时间」。 */
  readonly clock: { nowMs: number };
}

/** 组装一套不碰网络的服务；每个方法都是 vi.fn，方便断言调用。 */
export function fakeServices(options: FakeOptions = {}): FakeServices {
  let authed = options.authed ?? true;
  const replies = Object.fromEntries(
    BLOCK_NAMES.map((name) => [name, toReply(options[name], () => blockFixture(name))]),
  ) as Record<BlockName, BlockReply>;
  const fetchBlockFn = vi.fn((name: BlockName) => {
    const reply = replies[name];
    return reply instanceof Error ? Promise.reject(reply) : Promise.resolve(reply);
  });
  const clock = { nowMs: options.nowMs ?? FIXTURE_NOW_MS };
  const nowMs = () => clock.nowMs;
  const blockStore = createBlockStore({ fetchBlockFn: fetchBlockFn as unknown as FetchBlockFn, nowMs });
  const priceStore = createPriceStore({ symbol: "BTC", nowMs });
  if (options.price) priceStore.apply(options.price);
  const liveStore = createStore<StreamStatus>(options.live ?? "open");
  const syncScope = createStore<readonly BlockName[]>([]);
  return {
    blockStore,
    syncScope,
    liveStore,
    priceStore,
    priceFeed: { retain: vi.fn(() => vi.fn()) },
    clock,
    nowMs,
    storage: window.localStorage,
    replies,
    setAuthed: (next) => {
      authed = next;
    },
    auth: {
      login: vi.fn((code: string) => {
        if (code.toUpperCase().startsWith("DEMO")) {
          authed = true;
          return Promise.resolve({ ok: true as const });
        }
        return Promise.resolve({ ok: false as const, reason: "invalid_code" as const });
      }),
      logout: vi.fn(() => {
        authed = false;
        return Promise.resolve();
      }),
      fetchMe: vi.fn(() => (authed ? Promise.resolve(DEMO_ME) : Promise.reject(new UnauthorizedError()))),
    },
    // 与真实同步一致：只拉订阅范围（由路由决定）里的块；范围变了只拉新进来的，先标成对账中。
    startSync: vi.fn(() => {
      let loaded: readonly BlockName[] = [];
      const load = (): void => {
        const added = syncScope.getState().filter((name) => !loaded.includes(name));
        loaded = syncScope.getState();
        for (const name of added) void blockStore.refresh(name, { resume: true });
      };
      load();
      return vi.fn(syncScope.subscribe(load));
    }),
  };
}

export interface RenderAppOptions {
  readonly route?: string;
  readonly services?: FakeServices;
  readonly initialCode?: string | null;
}

/** 整套路由自带提醒层；单独渲染一个页面或一张卡片时补上，位置与真实应用相同。 */
function withAlerts(ui: ReactNode): ReactNode {
  return isValidElement(ui) && ui.type === AppRoutes ? ui : <AppAlerts>{ui}</AppAlerts>;
}

/** 在完整的 Provider 栈里渲染（路由 + 服务 + 偏好 + 会话 + 提醒）。 */
export function renderWithApp(
  ui: ReactNode,
  options: RenderAppOptions = {},
): RenderResult & { services: FakeServices } {
  const services = options.services ?? fakeServices();
  const result = render(
    <ServicesContext value={services}>
      <PrefsProvider>
        <MemoryRouter initialEntries={[options.route ?? "/"]}>
          <SessionProvider initialCode={options.initialCode ?? null}>{withAlerts(ui)}</SessionProvider>
        </MemoryRouter>
      </PrefsProvider>
    </ServicesContext>,
  );
  return { ...result, services };
}
