import { act, screen } from "@testing-library/react";

import type { BlockName } from "../../../contract/index.ts";
import { fakeServices, renderWithApp } from "../../../test/render.tsx";
import type { FakeOptions } from "../../../test/render.tsx";
import { PANORAMA_CONFIG } from "../config.ts";
import { PanoramaCard } from "../PanoramaCard.tsx";

/** 只在测试里用：把全景图用到的块先拉好，再渲染卡片。 */

const BLOCKS: readonly BlockName[] = ["panorama", "hl_positions", "liq_est", "cex_positions", "ladder", "chain_ladder", "range"];

export interface CardOptions extends FakeOptions {
  /** 预先存好的本机偏好（只写要改的字段）。 */
  readonly prefs?: Readonly<Record<string, unknown>>;
}

export async function renderCard({ prefs, ...options }: CardOptions = {}) {
  if (prefs !== undefined) window.localStorage.setItem(PANORAMA_CONFIG.storageKey, JSON.stringify(prefs));
  const services = fakeServices(options);
  for (const name of BLOCKS) await services.blockStore.refresh(name);
  const view = renderWithApp(<PanoramaCard />, { services });
  // 等会话检查落定，避免它的状态更新混进用例里。
  await act(async () => {
    await Promise.resolve();
  });
  return { ...view, services };
}

export function stage(): HTMLElement {
  return screen.getByRole("application");
}

/** 等控制器把累计的输入在下一帧提交。 */
export async function nextFrame(): Promise<void> {
  await act(async () => {
    await new Promise<void>((resolve) => {
      requestAnimationFrame(() => {
        resolve();
      });
    });
  });
}
