import { act, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import type { SentinelEvent } from "../../../contract/index.ts";
import { PREFS_KEY } from "../../../lib/prefs.ts";
import { stubNotification } from "../../../test/browserAlerts.ts";
import { blockFixture } from "../../../test/fixtures.ts";
import { FIXTURE_NOW_MS } from "../../../test/render.tsx";
import type { FakeServices } from "../../../test/render.tsx";
import { panel, renderTerminal } from "../../../test/terminal.tsx";

const market = blockFixture("sentinels");
const chain = blockFixture("chain_sentinels");
const MARKET_N = market.payload.events.length;
const CHAIN_N = chain.payload.events.length;
const T0 = market.generated_ms;

const card = () => panel("哨兵");
const items = () => within(card()).queryAllByTestId("sentinel-item");

function withEvents(events: readonly SentinelEvent[]) {
  return { ...chain, payload: { ...chain.payload, events: [...events] } };
}

function newEvent(n: number, patch: Partial<SentinelEvent> = {}): SentinelEvent {
  return {
    ...chain.payload.events[0]!,
    id: `feed${String(n).padStart(12, "0")}`,
    ts_ms: FIXTURE_NOW_MS,
    title: `链上新事件 ${n}`,
    severity: "warn",
    ...patch,
  };
}

async function pushChain(services: FakeServices, events: readonly SentinelEvent[]): Promise<void> {
  services.replies.chain_sentinels = { status: "ok", envelope: withEvents(events), etag: `"c-${events[0]?.id ?? ""}"` };
  await act(async () => {
    await services.blockStore.refresh("chain_sentinels");
  });
}

describe("哨兵流 · 两块都在", () => {
  it("两路事件合成一条流，最新的在前，计数相加", async () => {
    await renderTerminal();
    expect(items()).toHaveLength(MARKET_N + CHAIN_N);
    expect(within(card()).getByTestId("sentinel-meta")).toHaveTextContent(`显示 ${MARKET_N + CHAIN_N} / ${MARKET_N + CHAIN_N} 条`);
    expect(items()[0]).toHaveTextContent("HL 常盈利地址开仓（空头）");
    const cats = within(card()).getByRole("group", { name: "类别筛选" });
    expect(within(cats).getAllByRole("button").map((b) => b.textContent)).toEqual([
      "结构3", "行情32", "衍生品0", "持仓15", "期权1", "系统0",
    ]);
    expect(card()).toHaveTextContent("自定基线（sentinel-rules-v2、chain-sentinel-rules-v3）");
    expect(within(card()).queryByRole("note")).not.toBeInTheDocument();
  });

  it("链上事件写出触发时的箱体状态；当时没有附上的写明，不写「箱体状态暂不可用」", async () => {
    await renderTerminal({ sentinels: null });
    expect(items()[0]).toHaveTextContent("4H 箱体内，现价在价值区内");
    expect(items().at(-1)).toHaveTextContent("触发时没有附上箱体状态");
    expect(card()).not.toHaveTextContent("箱体状态暂不可用");
  });

  it("类别筛选同时作用于两路", async () => {
    const user = userEvent.setup();
    await renderTerminal();
    await user.click(within(card()).getByRole("button", { name: /持仓/ }));
    const kept = [...market.payload.events, ...chain.payload.events].filter((e) => e.cat !== "positioning");
    expect(items()).toHaveLength(kept.length);
  });
});

describe("哨兵流 · 只有一块", () => {
  it("链上侧没有数据：只列行情侧并说明", async () => {
    await renderTerminal({ chain_sentinels: null });
    expect(items()).toHaveLength(MARKET_N);
    expect(within(card()).getByRole("note")).toHaveTextContent("链上侧暂无数据：计算节点还没有推送过，当前只显示行情侧。");
  });

  it("行情侧没有数据：只列链上侧并说明", async () => {
    await renderTerminal({ sentinels: null });
    expect(items()).toHaveLength(CHAIN_N);
    expect(within(card()).getByRole("note")).toHaveTextContent("行情侧暂无数据");
  });

  it("两块都没有：显示一次「暂无数据」", async () => {
    await renderTerminal({ sentinels: null, chain_sentinels: null });
    expect(within(card()).getAllByText("暂无数据")).toHaveLength(1);
  });
});

describe("哨兵流 · 块过期", () => {
  it("只有链上侧过期：标在链上侧并说明新事件可能没到，列表不压暗", async () => {
    await renderTerminal({ chain_sentinels: { ...chain, generated_ms: T0 - 240_000 } });
    expect(card()).not.toHaveClass("panel--stale");
    expect(within(card()).getByText("数据过期").closest(".sides__item")).toHaveTextContent("链上侧");
    expect(within(card()).getByRole("note")).toHaveTextContent(/链上侧数据过期（最后更新于 5 分钟前），这一侧的新事件可能还没到/);
    expect(items()).toHaveLength(MARKET_N + CHAIN_N);
  });

  it("两侧都过期：整张卡压暗", async () => {
    await renderTerminal({ nowMs: T0 + 200_000 });
    expect(card()).toHaveClass("panel--stale");
    expect(within(card()).getAllByText("数据过期")).toHaveLength(2);
  });
});

describe("哨兵流 · 链上侧的新事件", () => {
  it("链上侧来了新事件：高亮、弹通知；行情侧不受影响", async () => {
    window.localStorage.setItem(PREFS_KEY, JSON.stringify({ theme: "dark", scale: 2, sentinelNotify: true }));
    const api = stubNotification({ permission: "granted" });
    const { services } = await renderTerminal();
    expect(card().querySelector(".is-fresh")).toBeNull();
    await pushChain(services, [newEvent(1), ...chain.payload.events]);
    expect(card().querySelectorAll(".is-fresh")).toHaveLength(1);
    expect(items()[0]).toHaveTextContent("链上新事件 1");
    expect(items()[0]).toHaveClass("is-fresh");
    expect(api.shown.map((n) => n.title)).toEqual(["注意 · 链上新事件 1"]);
  });

  it("链上侧比行情侧晚到：它的第一轮只当基线，刚发生的事件也不算新", async () => {
    const api = stubNotification({ permission: "granted" });
    window.localStorage.setItem(PREFS_KEY, JSON.stringify({ theme: "dark", scale: 2, sentinelNotify: true }));
    const { services } = await renderTerminal({ chain_sentinels: null });
    expect(items()).toHaveLength(MARKET_N);
    await pushChain(services, [newEvent(1), ...chain.payload.events]);
    expect(items()).toHaveLength(MARKET_N + CHAIN_N + 1);
    expect(card().querySelector(".is-fresh")).toBeNull();
    expect(api.shown).toHaveLength(0);
    await pushChain(services, [newEvent(2), newEvent(1), ...chain.payload.events]);
    expect(card().querySelectorAll(".is-fresh")).toHaveLength(1);
    expect(api.shown).toHaveLength(1);
  });
});
