import { act, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import type { PriceTick } from "../../contract/index.ts";
import { storePrefs } from "../../test/liveSync.ts";
import { FIXTURE_NOW_MS, fakeServices, renderWithApp } from "../../test/render.tsx";
import type { FakeOptions } from "../../test/render.tsx";
import { panel } from "../../test/terminal.tsx";
import { LadderCard } from "../terminal/ladder/LadderCard.tsx";
import { createPriceAlertStore } from "./priceAlertStore.ts";

const TICK: PriceTick = { symbol: "BTC", price: 97_433.1, ts_ms: FIXTURE_NOW_MS - 500 };

async function openLadder(options: FakeOptions = {}) {
  const user = userEvent.setup();
  const services = fakeServices({ chain_ladder: null, price: TICK, ...options });
  renderWithApp(<LadderCard />, { services, route: "/terminal" });
  const chip = await screen.findByRole("button", { name: /^裸 POC（月），99,850/ });
  return { user, services, chip };
}
const setButton = () => within(panel("价格梯度图")).queryByRole("button", { name: "到 99,850 提醒我" });

describe("梯度图条目明细里的「提醒我」", () => {
  it("只在点击固定后出现：悬停时明细不挡下面的条目", async () => {
    const { user, chip } = await openLadder();
    await user.hover(chip);
    expect(within(panel("价格梯度图")).getByRole("tooltip")).toBeInTheDocument();
    expect(setButton()).toBeNull();
    await user.click(chip);
    expect(setButton()).toBeInTheDocument();
    expect(within(screen.getByRole("tooltip")).queryByRole("button")).toBeNull(); // 提示框里不放能点的东西
  });

  it("点一下就设好，带上条目的名字；明细不关，可以当场取消", async () => {
    storePrefs({ sentinelSound: true });
    const { user, chip } = await openLadder();
    await user.click(chip);
    await user.click(setButton()!);
    expect(createPriceAlertStore(window.localStorage).getState().alerts).toMatchObject([
      { target: 99_850, side: "up", note: "裸 POC（月）", fired: null },
    ]);
    const card = panel("价格梯度图");
    expect(card).toHaveTextContent("已设：涨到 99,850 时提醒一次");
    expect(card).toHaveTextContent("只在本站页面打开时工作");
    expect(within(card).getByRole("tooltip")).toBeInTheDocument();
    await user.click(within(card).getByRole("button", { name: "取消提醒" }));
    expect(createPriceAlertStore(window.localStorage).getState().alerts).toEqual([]);
    expect(setButton()).toBeInTheDocument();
  });

  it("用键盘也够得着：按回车固定后，下一个就是「提醒我」", async () => {
    const { user, chip } = await openLadder();
    act(() => {
      chip.focus();
    });
    await user.keyboard("{Enter}");
    await user.tab();
    expect(setButton()).toHaveFocus();
    await user.keyboard("{Enter}");
    expect(panel("价格梯度图")).toHaveTextContent("已设：涨到 99,850 时提醒一次");
    // 焦点留在原处：接着按一下就是取消。
    expect(within(panel("价格梯度图")).getByRole("button", { name: "取消提醒" })).toHaveFocus();
    await user.keyboard("{Enter}");
    expect(setButton()).toHaveFocus();
  });

  it("手快双击：只算设一次，不会设好又立刻取消", async () => {
    const { user, chip } = await openLadder();
    await user.click(chip);
    await user.dblClick(setButton()!);
    expect(createPriceAlertStore(window.localStorage).getState().alerts).toMatchObject([{ target: 99_850 }]);
  });

  it("两个开关都关着时说清楚只在页面上显示", async () => {
    const { user, chip } = await openLadder();
    await user.click(chip);
    await user.click(setButton()!);
    expect(panel("价格梯度图")).toHaveTextContent("提示音和浏览器通知都关着，到价时只在页面右下角显示");
  });

  it("还没收到实时价时说明设不了", async () => {
    const { user, chip } = await openLadder({ price: null });
    await user.click(chip);
    await user.click(setButton()!);
    expect(panel("价格梯度图")).toHaveTextContent("还没收到实时价");
    expect(setButton()).toBeInTheDocument();
  });
});
