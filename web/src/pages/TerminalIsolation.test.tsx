import { act, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { AppRoutes } from "../app/AppRoutes.tsx";
import type { MarketBlock, SentinelEvent } from "../contract/index.ts";
import { stubNotification } from "../test/browserAlerts.ts";
import { blockFixture } from "../test/fixtures.ts";
import { freshEvent, liveServices, pull, storePrefs } from "../test/liveSync.ts";
import { fakeServices, renderWithApp } from "../test/render.tsx";
import { panel, renderTerminal } from "../test/terminal.tsx";

/** 读到 key 就抛错的数据：模拟「过了校验、但某张卡算不出来」。 */
function trapped<T extends object>(value: T, key: keyof T): T {
  return new Proxy(value, {
    get: (target, prop, receiver): unknown => {
      if (prop === key) throw new Error(`读不了 ${String(key)}`);
      return Reflect.get(target, prop, receiver);
    },
  });
}

const derivatives = blockFixture("derivatives");
const ladder = blockFixture("ladder");
const market = blockFixture("market");

beforeEach(() => {
  vi.spyOn(console, "error").mockImplementation(() => undefined);
});

describe("终端页 · 一张卡出错不连累别的", () => {
  it("单块卡片：标题与新鲜度还在，别的卡片照常", async () => {
    const payload = trapped(derivatives.payload, "oi");
    await renderTerminal({ derivatives: { ...derivatives, payload } });
    const broken = panel("全所 OI");
    expect(broken).toHaveTextContent("这张卡显示出错了");
    expect(broken).toHaveTextContent("其他卡片不受影响");
    expect(panel("资金费率")).not.toHaveTextContent("这张卡显示出错了");
    expect(panel("价格梯度图")).not.toHaveTextContent("这张卡显示出错了");
    expect(panel("哨兵")).not.toHaveTextContent("这张卡显示出错了");
    expect(within(panel("哨兵")).getAllByRole("listitem").length).toBeGreaterThan(0);
  });

  it("收到新一轮数据就自动恢复", async () => {
    const payload = trapped(derivatives.payload, "oi");
    const { services } = await renderTerminal({ derivatives: { ...derivatives, payload } });
    expect(panel("全所 OI")).toHaveTextContent("这张卡显示出错了");
    const next = { ...derivatives, generated_ms: derivatives.generated_ms + 60_000, content_hash: "f".repeat(64) };
    services.replies.derivatives = { status: "ok", envelope: next, etag: '"next"' };
    await act(async () => {
      await services.blockStore.refresh("derivatives");
    });
    expect(panel("全所 OI")).not.toHaveTextContent("这张卡显示出错了");
  });

  it("两块合成的卡片：合并时就出错，也只影响这一张", async () => {
    const payload = trapped(ladder.payload, "categories");
    await renderTerminal({ ladder: { ...ladder, payload } });
    expect(panel("价格梯度图")).toHaveTextContent("这张卡显示出错了");
    expect(panel("三级拐点")).not.toHaveTextContent("这张卡显示出错了");
  });

  it("KPI 条里一格出错，其余格子照常", async () => {
    const payload: MarketBlock = {
      ...market.payload,
      options_kpi: trapped(market.payload.options_kpi, "dvol"),
    };
    await renderTerminal({ market: { ...market, payload } });
    const kpis = within(screen.getByRole("region", { name: "关键指标" }));
    expect(kpis.getByRole("group", { name: "指标出错" })).toBeInTheDocument();
    expect(kpis.getByRole("group", { name: "MA55 趋势滤网" })).toHaveTextContent("只做多");
    expect(kpis.getByRole("group", { name: "BTC 现价" })).toBeInTheDocument();
  });
});

describe("哨兵卡自己出错", () => {
  /** 只有卡片要读 24 小时计数，提醒不读：让卡片算不出来，而事件照样到。 */
  function brokenFeed(added: readonly SentinelEvent[]) {
    const base = blockFixture("sentinels");
    const payload = trapped({ ...base.payload, events: [...added, ...base.payload.events] }, "counts_24h");
    return { ...base, payload };
  }

  it("提醒照常弹出，其余卡片不受影响", async () => {
    storePrefs({ sentinelNotify: true });
    const api = stubNotification({ permission: "granted" });
    const services = liveServices({ sentinels: brokenFeed([]) });
    renderWithApp(<AppRoutes />, { route: "/terminal", services });
    await waitFor(() => {
      expect(panel("哨兵")).toHaveTextContent("这张卡显示出错了");
    });
    expect(panel("资金费率")).not.toHaveTextContent("这张卡显示出错了");
    expect(api.shown).toHaveLength(0);

    services.replies.sentinels = { status: "ok", envelope: brokenFeed([freshEvent(1)]), etag: '"added"' };
    await pull(services, "sentinels");
    expect(panel("哨兵")).toHaveTextContent("这张卡显示出错了");
    expect(api.shown.map((note) => note.title)).toEqual(["注意 · 新事件 1"]);
  });
});

describe("外壳一层", () => {
  it("告警条自己出错：页面照常，并说明告警条看不到了", async () => {
    const payload = trapped(market.payload, "data_health");
    renderWithApp(<AppRoutes />, {
      route: "/terminal",
      services: fakeServices({ market: { ...market, payload } }),
    });
    expect(await screen.findByRole("region", { name: "资金费率" })).toBeInTheDocument();
    expect(screen.getByTestId("health-banner")).toHaveTextContent("告警条显示出错");
    expect(screen.queryByText("页面显示出错了")).not.toBeInTheDocument();
  });

  it("页面整个出错时顶栏还在，给「重新加载」", async () => {
    const squeeze = blockFixture("squeeze");
    const payload = trapped(squeeze.payload, "run");
    const services = fakeServices({ squeeze: { ...squeeze, payload } });
    renderWithApp(<AppRoutes />, { route: "/squeeze", services });
    expect(await screen.findByText("页面显示出错了")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "重新加载" })).toBeInTheDocument();
    expect(screen.getByRole("navigation", { name: "主导航" })).toBeInTheDocument();
  });
});
