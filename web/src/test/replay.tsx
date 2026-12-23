import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import type { NavigateFunction } from "react-router";
import { vi } from "vitest";

import { AppRoutes } from "../app/AppRoutes.tsx";
import { PrefsProvider } from "../app/PrefsProvider.tsx";
import { ServicesContext } from "../app/servicesContext.ts";
import { SessionProvider } from "../app/SessionProvider.tsx";
import type { BlockName, EnvelopeByBlock } from "../contract/index.ts";
import type { FetchSnapshotFn, FetchSnapshotResult, HistoryIndex } from "../data/history.ts";
import { ReplayProvider } from "../features/replay/ReplayProvider.tsx";
import { blockFixture } from "./fixtures.ts";
import { FIXTURE_NOW_MS, fakeServices } from "./render.tsx";
import type { FakeServices } from "./render.tsx";
import { NavigateGrabber, Probe } from "./replayProbe.tsx";

/** 回放的测试台：与 main.tsx 相同的嵌套，外加一个把内部状态摆到屏幕上的探针。 */

export const MIN = 60_000;
/** 2026-12-18 14:35（北京时间）。 */
export const AT = Date.UTC(2026, 11, 18, 6, 35);
export const INDEX: HistoryIndex = {
  firstMs: AT - 24 * 60 * MIN,
  lastMs: FIXTURE_NOW_MS - MIN,
  blocks: [{ name: "market", firstMs: AT - 24 * 60 * MIN, lastMs: FIXTURE_NOW_MS - MIN, count: 9 }],
};

export type Loose = (name: BlockName, atMs: number) => Promise<FetchSnapshotResult<BlockName>>;

/** 每个时刻的 market 价格不同，方便认出页面上显示的是哪个时刻。 */
export function priceAt(atMs: number): number {
  return 50_000 + (atMs - AT) / MIN;
}

export const snapshotOf: Loose = (name, atMs) => {
  const base: EnvelopeByBlock[BlockName] = blockFixture(name);
  const envelope =
    base.block === "market" && "price" in base.payload
      ? { ...base, payload: { ...base.payload, price: priceAt(atMs) } }
      : base;
  const generatedMs = atMs - 30_000;
  return Promise.resolve({
    status: "ok",
    envelope: { ...envelope, generated_ms: generatedMs } as EnvelopeByBlock[BlockName],
    snapshot: { generatedMs, lastSeenMs: generatedMs },
  });
};

let navigate: NavigateFunction | null = null;
/** 模拟浏览器的前进 / 后退。 */
export async function go(delta: number): Promise<void> {
  await navigate?.(delta);
}

export interface ReplaySetup {
  readonly route?: string;
  readonly snapshot?: Loose;
  readonly index?: () => Promise<HistoryIndex>;
  readonly services?: FakeServices;
  readonly initialCode?: string;
}

export function renderReplay(options: ReplaySetup = {}) {
  const services = options.services ?? fakeServices();
  const fetchSnapshotFn = vi.fn(options.snapshot ?? snapshotOf);
  const fetchIndexFn = vi.fn(options.index ?? (() => Promise.resolve(INDEX)));
  const now = { ms: 0 };
  render(
    <ServicesContext value={services}>
      <PrefsProvider>
        <MemoryRouter initialEntries={[options.route ?? `/terminal?at=${AT}`]}>
          <ReplayProvider
            fetchSnapshotFn={fetchSnapshotFn as unknown as FetchSnapshotFn}
            fetchIndexFn={fetchIndexFn}
          >
            <SessionProvider initialCode={options.initialCode ?? null}>
              <NavigateGrabber
                onReady={(current) => {
                  navigate = current;
                }}
              />
              <Probe
                onServices={(ms) => {
                  now.ms = ms;
                }}
              />
              <AppRoutes />
            </SessionProvider>
          </ReplayProvider>
        </MemoryRouter>
      </PrefsProvider>
    </ServicesContext>,
  );
  const calls = (name: BlockName) =>
    fetchSnapshotFn.mock.calls.filter(([block]) => block === name).map(([, at]) => at);
  return { services, fetchSnapshotFn, fetchIndexFn, calls, now };
}

export const text = (id: string) => screen.getByTestId(id).textContent;
export const banner = () => screen.findByRole("region", { name: "历史回放" });
