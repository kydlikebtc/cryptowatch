import { screen, waitFor } from "@testing-library/react";
import { expect } from "vitest";

import { TERMINAL_BLOCK_NAMES } from "../contract/index.ts";
import { TerminalPage } from "../pages/TerminalPage.tsx";
import { fakeServices, renderWithApp } from "./render.tsx";
import type { FakeOptions } from "./render.tsx";

/** 渲染终端页并等它订阅的块都拉完一轮（别的页面的块不会被拉取）。 */
export async function renderTerminal(opts: FakeOptions = {}) {
  const services = fakeServices(opts);
  const view = renderWithApp(<TerminalPage />, { services, route: "/terminal" });
  await screen.findByRole("heading", { name: "BTC 终端" });
  await waitFor(() => {
    const states = services.blockStore.getState();
    for (const name of TERMINAL_BLOCK_NAMES) {
      expect(states[name].status).not.toBe("idle");
      expect(states[name].refreshing).toBe(false);
    }
  });
  return { ...view, services };
}

/** 按标题取一张卡片。 */
export function panel(name: string): HTMLElement {
  return screen.getByRole("region", { name });
}
