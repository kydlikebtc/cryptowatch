import { createRoot } from "react-dom/client";
import type { Root } from "react-dom/client";
import { MemoryRouter } from "react-router";

import { PrefsProvider } from "../../../app/PrefsProvider.tsx";
import { ServicesContext } from "../../../app/servicesContext.ts";
import type { PrefsStorage } from "../../../lib/prefs.ts";
import { PanoramaCard } from "../PanoramaCard.tsx";
import { PERF_BUDGET } from "./budget.ts";
import { createPerfServices } from "./perfServices.ts";
import type { PerfServices } from "./perfServices.ts";
import { createProbe } from "./probe.ts";
import type { PanoramaProbe } from "./probe.ts";
import { worstCaseEnvelopes } from "./worstCase.ts";
import type { RawEnvelopes } from "./worstCase.ts";

declare global {
  interface Window {
    __panorama?: PanoramaProbe;
  }
}

/** 测量期间按固定间隔推实时价，让现价线也在动。返回停止函数。 */
function startPrices(services: PerfServices, base: number): () => void {
  let step = 0;
  const push = (): void => {
    step += 1;
    services.pushPrice(base + Math.sin(step / 3) * 150);
  };
  push();
  const timer = setInterval(push, PERF_BUDGET.priceTickMs);
  return () => {
    clearInterval(timer);
  };
}

export interface MountInput {
  readonly container: HTMLElement;
  readonly raw: RawEnvelopes;
  readonly storage: PrefsStorage;
}

export interface Mounted {
  readonly root: Root;
  readonly probe: PanoramaProbe;
  readonly dispose: () => void;
}

/** 用最坏样例渲染真正的全景图卡片；探针挂到 window.__panorama 供测量脚本调用。 */
export async function mountPerfPage({ container, raw, storage }: MountInput): Promise<Mounted> {
  const services = createPerfServices(worstCaseEnvelopes(raw), storage);
  await services.reload();
  const lastClose = services.blockStore.getState().panorama.envelope?.payload.views[0]?.candles.at(-1)?.[4] ?? 1;
  const stopPrices = startPrices(services, lastClose);
  const root = createRoot(container);
  root.render(
    <ServicesContext value={services}>
      <PrefsProvider>
        <MemoryRouter>
          <main className="page term">
            <PanoramaCard />
          </main>
        </MemoryRouter>
      </PrefsProvider>
    </ServicesContext>,
  );
  const probe = createProbe({
    root: document.documentElement,
    prepareBlocks: services.prepare,
    reloadBlocks: services.reload,
  });
  window.__panorama = probe;
  const dispose = (): void => {
    stopPrices();
    root.unmount();
    delete window.__panorama;
  };
  return { root, probe, dispose };
}
