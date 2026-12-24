import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { SENTINEL_CATS } from "../../../contract/index.ts";
import type { SentinelsBlock } from "../../../contract/index.ts";
import { blockFixture } from "../../../test/fixtures.ts";
import type { FakeOptions } from "../../../test/render.tsx";
import { panel, renderTerminal } from "../../../test/terminal.tsx";
import { FILTER_KEY } from "./sentinelFilter.ts";

const market = blockFixture("sentinels");
const chain = blockFixture("chain_sentinels");
const RECENT_N = market.payload.events.length + chain.payload.events.length;
const IMPORTANT_N = market.payload.important.length + chain.payload.important.length;

const card = () => panel("哨兵");
const items = () => within(card()).queryAllByTestId("sentinel-item");
const meta = () => within(card()).getByTestId("sentinel-meta");
const list = (name: RegExp) => within(card()).getByRole("radio", { name });

const withMarket = (patch: Partial<SentinelsBlock>) => ({ ...market, payload: { ...market.payload, ...patch } });
const withChain = (patch: Partial<SentinelsBlock>) => ({ ...chain, payload: { ...chain.payload, ...patch } });
const OLD: Partial<SentinelsBlock> = { important: [], important_n_24h: null };

async function openImportant(opts: FakeOptions = {}) {
  await renderTerminal(opts);
  await userEvent.click(list(/重要/));
}

describe("哨兵卡 · 最近 / 重要（24 小时）", () => {
  it("默认看最近；两个列表都带条数，切过去只剩注意与告警", async () => {
    await renderTerminal();
    expect(list(/最近/)).toBeChecked();
    expect(list(/最近/).closest("label")).toHaveTextContent(`最近 ${RECENT_N}`);
    expect(list(/重要/).closest("label")).toHaveTextContent(`重要（24 小时） ${IMPORTANT_N}`);
    expect(items()).toHaveLength(RECENT_N);
    await userEvent.click(list(/重要/));
    expect(items()).toHaveLength(IMPORTANT_N);
    expect(items().every((item) => /^(注意|告警)/.test(item.textContent))).toBe(true);
    expect(meta()).toHaveTextContent(`显示 ${IMPORTANT_N} / ${IMPORTANT_N} 条`);
  });

  it("看重要时，类别后的数字按这份清单数，筛选也作用在它上面", async () => {
    await openImportant();
    const all = [...market.payload.important, ...chain.payload.important];
    const positioning = all.filter((event) => event.cat === "positioning").length;
    const button = within(card()).getByRole("button", { name: /持仓/ });
    expect(button).toHaveTextContent(`持仓${positioning}`);
    await userEvent.click(button);
    expect(items()).toHaveLength(all.length - positioning);
  });

  it("清单没列全：写明一共多少、列出多少、先留哪些", async () => {
    await openImportant({ chain_sentinels: null, sentinels: withMarket({ important_n_24h: 75 }) });
    expect(card()).toHaveTextContent(`近 24 小时共 75 条，这里列出 ${market.payload.important.length} 条：先留告警，再留最新的注意。`);
  });

  it("近 24 小时真的没有：说没有", async () => {
    await openImportant({ chain_sentinels: null, sentinels: withMarket({ important: [], important_n_24h: 0 }) });
    expect(list(/重要/).closest("label")).toHaveTextContent("重要（24 小时） 0");
    expect(within(card()).getByText("近 24 小时没有重要事件")).toBeInTheDocument();
  });
});

describe("哨兵卡 · 旧快照没有重要清单", () => {
  it("两侧都没有：条数写「—」，说当时没有这份清单，不说成 0 条或没有告警", async () => {
    await openImportant({ sentinels: withMarket(OLD), chain_sentinels: withChain(OLD) });
    expect(list(/重要/).closest("label")).toHaveTextContent("重要（24 小时） —");
    expect(within(card()).getByText("当时没有这份清单")).toBeInTheDocument();
    expect(items()).toHaveLength(0);
    expect(card()).not.toHaveTextContent(/没有重要事件|重要（24 小时） 0|显示 0/);
  });

  it("只有一侧没有：照列另一侧，并写明缺的是哪一侧", async () => {
    await openImportant({ sentinels: withMarket(OLD) });
    expect(items()).toHaveLength(chain.payload.important.length);
    expect(card()).toHaveTextContent("行情侧当时没有这份清单，这里只有链上侧的。");
  });

  it("只有一侧没有、另一侧是 0 条：只说那一侧没有", async () => {
    await openImportant({
      sentinels: withMarket(OLD),
      chain_sentinels: withChain({ important: [], important_n_24h: 0 }),
    });
    expect(within(card()).getByText("链上侧近 24 小时没有重要事件")).toBeInTheDocument();
    expect(within(card()).queryByText("近 24 小时没有重要事件")).toBeNull();
  });
});

describe("哨兵卡 · 记住筛选", () => {
  it("刷新后还在；藏了类别时写明「已隐藏 N 类」，一点全部显示", async () => {
    const view = await renderTerminal();
    expect(within(card()).queryByRole("button", { name: "全部显示" })).toBeNull();
    await userEvent.click(within(card()).getByRole("button", { name: /行情/ }));
    await userEvent.click(within(card()).getByRole("button", { name: /结构/ }));
    await userEvent.click(within(card()).getByRole("radio", { name: "偏空" }));
    const kept = items().length;
    view.unmount();

    await renderTerminal();
    expect(items()).toHaveLength(kept);
    expect(within(card()).getByRole("button", { name: /行情/ })).toHaveAttribute("aria-pressed", "false");
    expect(card()).toHaveTextContent("已隐藏 2 类，只看偏空");
    await userEvent.click(within(card()).getByRole("button", { name: "全部显示" }));
    expect(items()).toHaveLength(RECENT_N);
    expect(card()).not.toHaveTextContent("已隐藏");
    expect(within(card()).getByRole("radio", { name: "全部" })).toBeChecked();
  });

  it("筛到一条都不剩时，也有说明与一键恢复", async () => {
    window.localStorage.setItem(
      FILTER_KEY,
      JSON.stringify({ view: "recent", offCats: SENTINEL_CATS, dir: "all" }),
    );
    await renderTerminal();
    expect(items()).toHaveLength(0);
    expect(within(card()).getByText("当前筛选下没有事件")).toBeInTheDocument();
    expect(card()).toHaveTextContent("已隐藏 6 类");
    await userEvent.click(within(card()).getByRole("button", { name: "全部显示" }));
    expect(items()).toHaveLength(RECENT_N);
  });

  it("存下来的内容坏了：按默认显示，不藏东西", async () => {
    window.localStorage.setItem(FILTER_KEY, JSON.stringify({ offCats: "market" }));
    await renderTerminal();
    expect(items()).toHaveLength(RECENT_N);
    expect(screen.queryByRole("button", { name: "全部显示" })).toBeNull();
  });
});
