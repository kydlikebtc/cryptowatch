import { act, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { APP_CONFIG } from "../../config.ts";
import type { PriceTick } from "../../contract/index.ts";
import { stubAudioContext } from "../../test/browserAlerts.ts";
import { FIXTURE_NOW_MS, fakeServices, renderWithApp } from "../../test/render.tsx";
import type { FakeServices } from "../../test/render.tsx";
import { PriceKpi } from "../terminal/PriceKpi.tsx";

const TICK: PriceTick = { symbol: "BTC", price: 97_400, ts_ms: FIXTURE_NOW_MS };

const entry = () => screen.getByRole("button", { name: /^到价提醒/ });
const drawer = () => screen.getByRole("dialog", { name: "到价提醒" });
const input = () => within(drawer()).getByRole("textbox", { name: "提醒价位（美元）" });
const list = (name: string) => within(drawer()).getByRole("list", { name });

async function openDrawer(services: FakeServices = fakeServices({ price: TICK })) {
  const user = userEvent.setup();
  renderWithApp(<PriceKpi block={null} />, { services });
  await user.click(entry());
  const add = async (raw: string) => {
    await user.clear(input());
    await user.type(input(), `${raw}{Enter}`);
  };
  const tick = (price: number, atS: number) => {
    act(() => {
      services.priceStore.apply({ ...TICK, price, ts_ms: TICK.ts_ms + atS * 1000 });
    });
  };
  return { user, services, add, tick };
}

describe("现价格子里的「到价提醒」", () => {
  it("写明只在页面打开时工作、只存在本机、最多几条；还没有提醒时教怎么设", async () => {
    await openDrawer();
    expect(drawer()).toHaveTextContent("只在本站页面打开时工作");
    expect(drawer()).toHaveTextContent("只存在这个浏览器里");
    expect(drawer()).toHaveTextContent(`最多 ${APP_CONFIG.priceAlerts.max} 条`);
    expect(drawer()).toHaveTextContent("还没有提醒");
    expect(drawer()).toHaveTextContent("现价 97,400.00");
  });

  it("边填边说明是等涨到还是等跌到；添加后列出来，按钮上带条数", async () => {
    const { user, add } = await openDrawer();
    await user.type(input(), "100,000");
    expect(drawer()).toHaveTextContent("比现价高 2.67%，涨到 100,000 时提醒一次");
    await user.click(within(drawer()).getByRole("button", { name: "添加" }));
    expect(input()).toHaveValue("");
    await add("95000");
    const rows = within(list("等待中")).getAllByRole("listitem");
    expect(rows.map((row) => row.textContent)).toEqual([
      expect.stringContaining("涨到 100,000距现价 +2.67%"),
      expect.stringContaining("跌到 95,000距现价 −2.46%"),
    ]);
    await user.click(within(drawer()).getByRole("button", { name: "关闭" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(entry()).toHaveTextContent("到价提醒 2");
    expect(entry()).toHaveFocus();
  });

  it.each([
    ["abc", "请填一个价位"],
    ["", "请填一个价位"],
    ["97400", "现在就是这个价"],
    ["1000000", "离现价太远"],
  ])("填「%s」时说明为什么不行，不添加", async (raw, message) => {
    const { user } = await openDrawer();
    if (raw !== "") await user.type(input(), raw);
    await user.click(within(drawer()).getByRole("button", { name: "添加" }));
    expect(within(drawer()).getByRole("status")).toHaveTextContent(message);
    expect(drawer()).toHaveTextContent("还没有提醒");
  });

  it("还没收到实时价时说明设不了", async () => {
    const { add } = await openDrawer(fakeServices());
    await add("100000");
    expect(within(drawer()).getByRole("status")).toHaveTextContent("还没收到实时价");
    expect(drawer()).toHaveTextContent("现价 —");
  });

  it("到价后移到「已触发」，写明什么时候、当时什么价；可以再设一次、删掉或一起清掉", async () => {
    const { user, add, tick } = await openDrawer();
    await add("97500");
    await add("97600");
    tick(97_655, 60);
    const fired = within(list("已触发")).getAllByRole("listitem");
    expect(fired).toHaveLength(2);
    expect(fired[0]).toHaveTextContent(/涨到 97,600.*触发，当时 97,655\.00；中间有 1 分钟没收到价格，恢复时已经越过/);
    await user.click(within(fired[0]!).getByRole("button", { name: "再设一次：涨到 97,600" }));
    expect(list("等待中")).toHaveTextContent("跌到 97,600");
    expect(within(list("已触发")).getAllByRole("listitem")).toHaveLength(1);
    await user.click(within(drawer()).getByRole("button", { name: "删除：跌到 97,600" }));
    expect(within(drawer()).queryByRole("list", { name: "等待中" })).toBeNull();
    await user.click(within(drawer()).getByRole("button", { name: "清掉已触发的" }));
    expect(drawer()).toHaveTextContent("还没有提醒");
  });

  it("「再设一次」没设成时说明原因，不是点了没反应", async () => {
    const { user, add, tick } = await openDrawer();
    await add("97500");
    tick(97_500, 1);
    const row = within(list("已触发")).getByRole("listitem");
    await user.click(within(row).getByRole("button", { name: "再设一次：涨到 97,500" }));
    expect(within(row).getByRole("alert")).toHaveTextContent("现在就是这个价");
    tick(97_450, 2);
    await user.click(within(row).getByRole("button", { name: "再设一次：涨到 97,500" }));
    expect(list("等待中")).toHaveTextContent("涨到 97,500");
    expect(within(drawer()).queryByRole("alert")).toBeNull();
  });

  it("边填边给的说明跟着实时价变，但不逐条念给读屏；只有没设成才主动念", async () => {
    const { user, tick } = await openDrawer();
    const live = within(drawer()).getByRole("status");
    await user.type(input(), "100000");
    expect(input()).toHaveAccessibleDescription(/比现价高 2\.67%/);
    tick(97_300, 1);
    expect(input()).toHaveAccessibleDescription(/比现价高 2\.77%/);
    expect(live).toBeEmptyDOMElement();
    await user.clear(input());
    await user.type(input(), "97300{Enter}");
    expect(live).toHaveTextContent("现在就是这个价");
  });

  it("写明价格约每秒才来一次：一秒里碰一下又弹回的看不到", async () => {
    await openDrawer();
    expect(drawer()).toHaveTextContent("约每秒更新一次");
  });

  it("两个开关都关着时说清楚只在页面上显示；在抽屉里就能打开", async () => {
    stubAudioContext();
    const { user } = await openDrawer();
    const quiet = "提示音和浏览器通知都关着，到价时只在页面右下角显示";
    expect(drawer()).toHaveTextContent(quiet);
    expect(drawer()).toHaveTextContent("和哨兵提醒共用");
    await user.click(within(drawer()).getByRole("switch", { name: "提示音" }));
    expect(within(drawer()).getByRole("switch", { name: "提示音" })).toHaveAttribute("aria-checked", "true");
    expect(drawer()).not.toHaveTextContent(quiet);
  });

  it("存不进浏览器时说明关掉页面就没了", async () => {
    const full = { getItem: vi.fn(() => null), setItem: vi.fn(() => { throw new Error("quota"); }) };
    const { add } = await openDrawer({ ...fakeServices({ price: TICK }), storage: full });
    await add("100000");
    expect(list("等待中")).toHaveTextContent("涨到 100,000");
    expect(drawer()).toHaveTextContent("浏览器没让保存，关掉页面后这些提醒就没了");
  });
});
