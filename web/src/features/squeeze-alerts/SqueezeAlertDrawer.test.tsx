import { act, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { AppRoutes } from "../../app/AppRoutes.tsx";
import { stubNotification } from "../../test/browserAlerts.ts";
import { squeezeFixture } from "../../test/fixtures.ts";
import { storePrefs } from "../../test/liveSync.ts";
import { fakeServices, renderWithApp } from "../../test/render.tsx";
import { AT, renderReplay } from "../../test/replay.tsx";
import { stageName } from "../../test/squeezeRounds.ts";
import { SQUEEZE_ALERTS_KEY } from "./squeezeAlertSettings.ts";

const stored = (): unknown => JSON.parse(window.localStorage.getItem(SQUEEZE_ALERTS_KEY) ?? "null");
const entry = () => screen.findByRole("button", { name: /^妖币提醒/ });

async function openDrawer() {
  const services = fakeServices();
  renderWithApp(<AppRoutes />, { route: "/squeeze", services });
  await userEvent.click(await entry());
  return { services, drawer: within(screen.getByRole("dialog", { name: "妖币提醒" })) };
}

describe("妖币提醒 · 设置抽屉", () => {
  it("默认：总开关关着；打开后提醒两个输出开关都关着，选阶段会存下来", async () => {
    const { drawer } = await openDrawer();
    const master = drawer.getByRole("switch", { name: "妖币提醒" });
    expect(master).toHaveAttribute("aria-checked", "false");
    expect(drawer.queryByText(/现在不会提醒/)).toBeNull();
    await userEvent.click(master);
    expect(master).toHaveAttribute("aria-checked", "true");
    expect(drawer.getByText(/现在不会提醒/)).toBeInTheDocument();
    expect(drawer.getByRole("checkbox", { name: stageName("STEALTH") })).toBeChecked();
    expect(drawer.queryByRole("checkbox", { name: stageName("WATCH") })).toBeNull();
    await userEvent.click(drawer.getByRole("checkbox", { name: stageName("PUMPING") }));
    await userEvent.click(drawer.getByRole("checkbox", { name: stageName("STEALTH") }));
    expect(stored()).toEqual({ on: true, stages: ["IGNITE", "PUMPING"], watch: [] });
    expect(drawer.getByText(/6 小时内再次进入同一阶段不重复提醒/)).toBeInTheDocument();
  });

  it("关注名单：按代号加，写出它现在在哪个阶段；重复、看不懂时说明；能删", async () => {
    const { drawer } = await openDrawer();
    const input = drawer.getByRole("textbox", { name: "标的代号" });
    await userEvent.type(input, "zephusdt{Enter}");
    await userEvent.type(input, "nope{Enter}");
    const list = within(drawer.getByRole("list", { name: "关注的标的" }));
    const [zeph, nope] = list.getAllByRole("listitem");
    expect(zeph).toHaveTextContent(`ZEPH币安 ${stageName("PUMPING")} · OKX ${stageName("PUMPING")}`);
    expect(nope).toHaveTextContent("NOPE这一轮不在榜上");
    expect(input).toHaveValue("");
    await userEvent.type(input, "ZEPH{Enter}");
    expect(drawer.getByRole("status")).toHaveTextContent("已经在名单里");
    await userEvent.clear(input);
    await userEvent.click(drawer.getByRole("button", { name: "关注" }));
    expect(drawer.getByRole("status")).toHaveTextContent("请填标的代号");
    await userEvent.click(drawer.getByRole("button", { name: "不再关注 NOPE" }));
    expect(stored()).toMatchObject({ watch: ["ZEPH"] });
  });

  it("按 Esc 关掉，焦点回到入口；入口写明开着", async () => {
    const { drawer } = await openDrawer();
    await userEvent.click(drawer.getByRole("switch", { name: "妖币提醒" }));
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(await entry()).toHaveFocus();
    expect(await entry()).toHaveTextContent("妖币提醒 开");
  });

  it("别的标签页改了设置：这边跟着变", async () => {
    const { drawer } = await openDrawer();
    window.localStorage.setItem(SQUEEZE_ALERTS_KEY, JSON.stringify({ on: true, stages: [], watch: ["AAA"] }));
    act(() => {
      window.dispatchEvent(new StorageEvent("storage", { key: SQUEEZE_ALERTS_KEY }));
    });
    expect(drawer.getByRole("switch", { name: "妖币提醒" })).toHaveAttribute("aria-checked", "true");
    expect(drawer.getByText("AAA")).toBeInTheDocument();
  });
});

describe("妖币提醒 · 标的明细里的关注按钮", () => {
  const expand = async () => {
    await userEvent.click((await screen.findAllByRole("button", { name: /展开/ }))[0]!);
    return within(await screen.findByTestId("candidate-detail"));
  };

  it("提醒没开：明细里不多出按钮", async () => {
    renderWithApp(<AppRoutes />, { route: "/squeeze" });
    expect((await expand()).queryByRole("button", { name: /关注/ })).toBeNull();
  });

  it("提醒开着：点一下关注、再点取消", async () => {
    storePrefs({ sentinelNotify: true });
    stubNotification({ permission: "granted" });
    window.localStorage.setItem(SQUEEZE_ALERTS_KEY, JSON.stringify({ on: true, stages: ["IGNITE"], watch: [] }));
    renderWithApp(<AppRoutes />, { route: "/squeeze" });
    const detail = await expand();
    await userEvent.click(detail.getByRole("button", { name: /^关注 / }));
    expect(stored()).toMatchObject({ watch: [expect.any(String)] });
    await userEvent.click(detail.getByRole("button", { name: /^已关注 / }));
    expect(stored()).toMatchObject({ watch: [] });
  });
});

describe("妖币提醒 · 改过名的合约", () => {
  const FIXTURE = squeezeFixture();
  const [first, ...rest] = FIXTURE.payload.candidates;
  /** 升级前的快照：榜首还写着旧代号。 */
  const old = {
    ...FIXTURE,
    payload: {
      ...FIXTURE.payload,
      candidates: [{ ...first!, exchange: "binance" as const, sym: "RAYSOL", inst_id: "RAYSOLUSDT", is_dual: false }, ...rest],
    },
  };

  it("以前关注的旧代号换成现名，照样对得上榜；明细里认得已关注", async () => {
    window.localStorage.setItem(SQUEEZE_ALERTS_KEY, JSON.stringify({ on: true, stages: [], watch: ["RAYSOL"] }));
    renderWithApp(<AppRoutes />, { route: "/squeeze", services: fakeServices({ squeeze: old }) });
    await userEvent.click((await screen.findAllByRole("button", { name: /展开.*RAYSOL/ }))[0]!);
    expect(within(await screen.findByTestId("candidate-detail")).getByRole("button", { name: "已关注 RAY" })).toBeInTheDocument();
    await userEvent.click(await entry());
    const drawer = within(screen.getByRole("dialog", { name: "妖币提醒" }));
    const item = within(drawer.getByRole("list", { name: "关注的标的" })).getByRole("listitem");
    expect(item).toHaveTextContent(`RAY币安 ${stageName(first!.stage_code)}`);
  });
});

describe("妖币提醒 · 历史回放", () => {
  it("入口停用并写明原因", async () => {
    renderReplay({ route: `/squeeze?at=${AT}` });
    const button = await entry();
    expect(button).toBeDisabled();
    expect(button).toHaveAttribute("title", "回放时不提醒，回到实时后按你的设置恢复");
  });
});
