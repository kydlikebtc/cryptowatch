import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { AppRoutes } from "../../app/AppRoutes.tsx";
import { FIXTURE_NOW_MS, fakeServices, renderWithApp } from "../../test/render.tsx";
import type { FakeServices } from "../../test/render.tsx";
import { AT, renderReplay } from "../../test/replay.tsx";
import { panel } from "../../test/terminal.tsx";
import type { PriceAlert } from "./priceAlertModel.ts";
import { PRICE_ALERTS_KEY } from "./priceAlertStore.ts";

/** 到价提醒接进整套应用：在哪个页面都工作、退出登录就停、历史回放时锁住。 */
const LOCKED = "回放时不提醒，回到实时后按你的设置恢复";

const waitingAt = (target: number): PriceAlert => ({
  id: `a${target}`,
  target,
  side: "up",
  note: null,
  setMs: FIXTURE_NOW_MS - 60_000,
  fired: null,
});
const put = (...alerts: readonly PriceAlert[]): void => {
  window.localStorage.setItem(PRICE_ALERTS_KEY, JSON.stringify(alerts));
};
const tick = (services: FakeServices, price: number, atS: number): void => {
  act(() => {
    services.priceStore.apply({ symbol: "BTC", price, ts_ms: FIXTURE_NOW_MS + atS * 1000 });
  });
};
const notice = () => screen.queryByRole("alert", { name: "到价" });

describe("到价提醒 · 整套应用", () => {
  it("在妖币页也提醒；退出登录后不再判断", async () => {
    put(waitingAt(97_500), waitingAt(98_000));
    const services = fakeServices();
    renderWithApp(<AppRoutes />, { route: "/squeeze", services });
    await screen.findByRole("heading", { name: "妖币雷达" });
    // 标题出现时副作用未必跑完，盯价的订阅可能还没挂上；块到齐说明那一轮副作用已经跑过。
    await waitFor(() => {
      expect(services.blockStore.getState().squeeze.status).toBe("ready");
    });
    tick(services, 97_400, 0);
    expect(notice()).toBeNull();
    tick(services, 97_510, 1);
    expect(notice()).toHaveTextContent("BTC 涨到 97,500");
    await userEvent.click(screen.getByRole("button", { name: "退出" }));
    await screen.findByRole("button", { name: "登录" });
    expect(notice()).toBeNull();
    tick(services, 98_100, 2);
    const stored: unknown = JSON.parse(window.localStorage.getItem(PRICE_ALERTS_KEY)!);
    expect(stored).toMatchObject([{ fired: { price: 97_510 } }, { target: 98_000, fired: null }]);
  });

  it("历史回放时：两个入口停用并写明原因，已触发的提示也不显示；历史价格不会触发；回到实时恢复", async () => {
    const firedMs = FIXTURE_NOW_MS - 30_000;
    const fired = { ms: firedMs, foundMs: firedMs, price: 97_300, found: { kind: "live" as const }, seen: false };
    // 回放时刻的价格是 50,000 上下：「涨到 40,000」要是拿它判断就会误触发。
    put({ ...waitingAt(97_200), fired }, waitingAt(40_000));
    renderReplay({ route: `/terminal?at=${AT}` });
    const entry = await screen.findByRole("button", { name: /^到价提醒/ });
    expect(entry).toBeDisabled();
    expect(entry).toHaveAttribute("title", LOCKED);
    const ladder = within(await screen.findByRole("region", { name: "价格梯度图" }));
    await userEvent.click(await ladder.findByRole("button", { name: "显示全部" }));
    await userEvent.click(await ladder.findByRole("button", { name: /^裸 POC（月），99,850/ }));
    expect(ladder.getByRole("button", { name: "到 99,850 提醒我" })).toBeDisabled();
    expect(panel("价格梯度图")).toHaveTextContent(LOCKED);
    expect(notice()).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "回到实时" }));
    expect(await screen.findByRole("button", { name: "到价提醒 1" })).toBeEnabled();
    expect(notice()).toHaveTextContent("BTC 涨到 97,200");
  }, 20_000);
});
