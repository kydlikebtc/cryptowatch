import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Component } from "react";
import type { ReactNode } from "react";
import { describe, expect, it, vi } from "vitest";

import { getRecentLogs } from "../lib/logger.ts";
import { stubNotification } from "../test/browserAlerts.ts";
import { freshEvent, liveServices, pull, serverAdds, storePrefs } from "../test/liveSync.ts";
import { renderWithApp } from "../test/render.tsx";
import type { FakeServices } from "../test/render.tsx";
import { AT, renderReplay } from "../test/replay.tsx";
import { panel } from "../test/terminal.tsx";
import { AppRoutes } from "./AppRoutes.tsx";

const nav = (name: string) => userEvent.click(screen.getByRole("link", { name }));

class Boundary extends Component<{ readonly children: ReactNode }, { readonly failed: boolean }> {
  override state = { failed: false };
  static getDerivedStateFromError() {
    return { failed: true };
  }
  override render() {
    return this.state.failed ? <p>出错了</p> : this.props.children;
  }
}

function Broken(): ReactNode {
  throw new Error("卡片抛错");
}

async function settled(services: FakeServices): Promise<void> {
  await waitFor(() => {
    const scope = services.syncScope.getState();
    expect(scope.length).toBeGreaterThan(0);
    for (const name of scope) expect(services.blockStore.getState()[name].status).toBe("ready");
  });
}

async function openSqueeze(prefs: Record<string, unknown> = { sentinelNotify: true }) {
  storePrefs(prefs);
  const api = stubNotification({ permission: "granted" });
  const services = liveServices();
  renderWithApp(<AppRoutes />, { route: "/squeeze", services });
  await screen.findByRole("heading", { name: "妖币雷达" });
  await settled(services);
  return { api, services };
}

describe("全站哨兵提醒", () => {
  it("开关开着：停在妖币页也提醒，行情侧与链上侧都算", async () => {
    const { api, services } = await openSqueeze();
    expect(api.shown).toHaveLength(0); // 打开页面时已有的事件只当基线
    serverAdds(services, "sentinels", [freshEvent(1)]);
    await pull(services, "sentinels");
    serverAdds(services, "chain_sentinels", [freshEvent(2, { cat: "positioning" })]);
    await pull(services, "chain_sentinels");
    expect(api.shown.map((note) => note.title)).toEqual(["注意 · 新事件 1", "注意 · 新事件 2"]);
  });

  it("页面里的内容整个崩掉：提醒照常", async () => {
    vi.spyOn(console, "error").mockImplementation(() => undefined); // React 会把抛出的错误再打一遍
    storePrefs({ sentinelNotify: true });
    const api = stubNotification({ permission: "granted" });
    const services = liveServices();
    renderWithApp(
      <Boundary>
        <Broken />
      </Boundary>,
      { route: "/terminal", services },
    );
    expect(await screen.findByText("出错了")).toBeInTheDocument();
    await settled(services);
    serverAdds(services, "sentinels", [freshEvent(1)]);
    await pull(services, "sentinels");
    expect(api.shown.map((note) => note.title)).toEqual(["注意 · 新事件 1"]);
  });

  it("开关都关：妖币页不去取哨兵数据", async () => {
    const { services } = await openSqueeze({});
    expect(services.syncScope.getState()).toEqual(["squeeze", "core"]);
    expect(services.blockStore.getState().sentinels.status).toBe("idle");
  });

  it("切页面不重复提醒；在妖币页到的新事件，进终端页时还在高亮", async () => {
    const { api, services } = await openSqueeze();
    serverAdds(services, "sentinels", [freshEvent(1)]);
    await pull(services, "sentinels");
    await nav("BTC 终端");
    await settled(services);
    expect(api.shown).toHaveLength(1);
    expect(within(panel("哨兵")).getByText("新", { selector: ".sev__new" })).toBeInTheDocument();
    await nav("妖币雷达");
    await settled(services);
    expect(api.shown).toHaveLength(1);
  });

  it("权限被浏览器收回后来了事件：弹不出来，顶栏说明原因；点掉后消失", async () => {
    const { api, services } = await openSqueeze();
    api.setPermission("denied");
    serverAdds(services, "sentinels", [freshEvent(1)]);
    await pull(services, "sentinels");
    expect(api.shown).toHaveLength(0);
    const top = within(screen.getByRole("banner"));
    expect(top.queryByRole("button", { name: "提醒开" })).toBeNull();
    expect(top.getByRole("status")).toHaveTextContent("通知已关：没有权限");
    await userEvent.click(top.getByRole("button", { name: "收起这句说明" }));
    expect(top.queryByText("通知已关：没有权限")).toBeNull();
  });

  it("静音期间发生的事件，恢复提醒后不补；之后的照常", async () => {
    const { api, services } = await openSqueeze();
    await userEvent.click(screen.getByRole("button", { name: "提醒开" }));
    expect(services.syncScope.getState()).toEqual(["squeeze", "core"]);
    serverAdds(services, "sentinels", [freshEvent(1)]);
    await userEvent.click(screen.getByRole("button", { name: "提醒已关" }));
    await settled(services);
    expect(services.syncScope.getState()).toContain("sentinels");
    const titles = () => api.shown.map((note) => note.title).filter((title) => title !== "通知已开启");
    expect(titles()).toEqual([]);
    serverAdds(services, "sentinels", [freshEvent(2), freshEvent(1)]);
    await pull(services, "sentinels");
    expect(titles()).toEqual(["注意 · 新事件 2"]);
  });

  it("历史回放时静音；回到实时后，回放期间发生的事件不补响", async () => {
    storePrefs({ sentinelNotify: true });
    const api = stubNotification({ permission: "granted" });
    const services = liveServices();
    renderReplay({ services, route: "/squeeze" });
    await screen.findByRole("heading", { name: "妖币雷达" });
    await settled(services);
    await nav("BTC 终端");
    await settled(services);
    expect(screen.getByRole("button", { name: "提醒开" })).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "回放" }));
    await screen.findByRole("region", { name: "历史回放" });
    // 只看顶栏的「提醒开 / 提醒已关」；价格格子里的「到价提醒」按钮回放时照样在，只是停用。
    expect(screen.queryByRole("button", { name: /^提醒/ })).toBeNull();
    serverAdds(services, "sentinels", [freshEvent(1)]);
    await userEvent.click(screen.getByRole("button", { name: "回到实时" }));
    await settled(services);
    await act(async () => {
      await Promise.resolve();
    });
    expect(api.shown).toHaveLength(0);
    serverAdds(services, "sentinels", [freshEvent(2), freshEvent(1)]);
    await pull(services, "sentinels");
    expect(api.shown.map((note) => note.title)).toEqual(["注意 · 新事件 2"]);
  });

  it("从妖币页进回放：横幅里写明回放时不提醒", async () => {
    const { services } = renderReplay({ route: "/squeeze" });
    await screen.findByRole("heading", { name: "妖币雷达" });
    await settled(services); // 数据到位时骨架换成正式页面，骨架上的回放按钮随之移除：要点换好之后的那个
    await userEvent.click(screen.getByRole("button", { name: "回放" }));
    expect(await screen.findByRole("region", { name: "历史回放" })).toHaveTextContent(
      "回放时不提醒，回到实时后按你的设置恢复",
    );
  });

  it("进回放时权限已经没了：回放里开关本来就停着，不说「开关已关闭」；回到实时再说", async () => {
    storePrefs({ sentinelNotify: true });
    const api = stubNotification({ permission: "granted" });
    renderReplay({ route: "/terminal" });
    await screen.findByRole("region", { name: "哨兵" });
    api.setPermission("denied");
    await userEvent.click(screen.getByRole("button", { name: "回放" }));
    await screen.findByRole("region", { name: "历史回放" });
    await within(await screen.findByRole("region", { name: "哨兵" })).findAllByTestId("sentinel-item");
    expect(screen.queryByText(/开关已关闭/)).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "回到实时" }));
    expect(await screen.findByText(/开关已关闭/)).toBeInTheDocument();
    expect(within(screen.getByRole("banner")).getByRole("status")).toHaveTextContent("通知已关：没有权限");
  });

  it("从终端页的回放直接去妖币页：刚才提醒过的事件不会再响一遍", async () => {
    storePrefs({ sentinelNotify: true });
    const api = stubNotification({ permission: "granted" });
    const services = liveServices();
    renderReplay({ services, route: "/terminal" });
    await screen.findByRole("heading", { name: "BTC 终端" });
    await settled(services);
    serverAdds(services, "sentinels", [freshEvent(1)]);
    await pull(services, "sentinels");
    expect(api.shown).toHaveLength(1);
    await userEvent.click(screen.getByRole("button", { name: "回放" }));
    await screen.findByRole("region", { name: "历史回放" });
    await within(await screen.findByRole("region", { name: "哨兵" })).findAllByTestId("sentinel-item");
    await nav("妖币雷达");
    await settled(services);
    expect(screen.queryByRole("region", { name: "历史回放" })).toBeNull();
    expect(api.shown).toHaveLength(1);
    expect(getRecentLogs().filter((entry) => entry.event === "sentinel.fresh")).toHaveLength(1);
  });

  it("在妖币页的回放里也一样：退出后不把回放期间的事件当成新的", async () => {
    storePrefs({ sentinelNotify: true });
    const api = stubNotification({ permission: "granted" });
    const services = liveServices();
    // 先让实时存储里有一份旧的哨兵数据，再进回放。
    await services.blockStore.refresh("sentinels");
    serverAdds(services, "sentinels", [freshEvent(1)]);
    renderReplay({ services, route: `/squeeze?at=${AT}` });
    await screen.findByRole("region", { name: "历史回放" });
    await userEvent.click(screen.getByRole("button", { name: "回到实时" }));
    await settled(services);
    expect(services.blockStore.getState().sentinels.envelope?.payload.events[0]?.title).toBe("新事件 1");
    expect(api.shown).toHaveLength(0);
  });
});
