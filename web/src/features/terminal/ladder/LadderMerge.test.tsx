import { act, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it } from "vitest";

import { ApiError } from "../../../data/http.ts";
import { getRecentLogs, setLogLevel } from "../../../lib/logger.ts";
import { TerminalPage } from "../../../pages/TerminalPage.tsx";
import { blockFixture } from "../../../test/fixtures.ts";
import { FIXTURE_NOW_MS, fakeServices, renderWithApp } from "../../../test/render.tsx";
import { panel, renderTerminal } from "../../../test/terminal.tsx";

const market = blockFixture("ladder");
const chain = blockFixture("chain_ladder");
const MARKET_N = market.payload.upcoming.length + market.payload.past.length;
const CHAIN_N = chain.payload.upcoming.length + chain.payload.past.length;
const T0 = market.generated_ms;

const card = () => panel("价格梯度图");
const meta = () => within(card()).getByTestId("ladder-meta");
const toggles = () => within(card()).getByRole("group", { name: "类别开关" });
const chips = (selector: string) => card().querySelectorAll(`.lchip${selector}`);

/** 全部价位都排出来，条数才等于样例总数。 */
async function showAll() {
  await userEvent.setup().click(within(card()).getByRole("button", { name: "显示全部" }));
}

afterEach(() => {
  setLogLevel("warn");
});

describe("价格梯度图 · 两块都在", () => {
  it("行情侧与链上侧的条目排在同一张图里，类别开关两侧都有", async () => {
    await renderTerminal();
    await showAll();
    expect(meta()).toHaveTextContent(`${MARKET_N + CHAIN_N} 条`);
    expect(within(toggles()).getAllByRole("button")).toHaveLength(
      market.payload.categories.length + chain.payload.categories.length,
    );
    for (const name of [/HL 清算密集位（实测）/, /清算估算带（模型）/, /CEX 估算批次/, /成交量分布/]) {
      expect(within(toggles()).getByRole("button", { name })).toHaveAttribute("aria-pressed", "true");
    }
    expect(within(card()).queryByRole("note")).not.toBeInTheDocument();
    expect(card()).toHaveTextContent("现价、桶宽与视野以行情侧为准");
  });

  it("新类别可以单独关掉再打开", async () => {
    const user = userEvent.setup();
    await renderTerminal();
    await showAll();
    const liq = within(toggles()).getByRole("button", { name: /HL 清算密集位/ });
    await user.click(liq);
    const n = chain.payload.upcoming.filter((item) => item.cat === "hl_liq").length;
    expect(meta()).toHaveTextContent(`${MARKET_N + CHAIN_N - n} 条`);
    await user.click(liq);
    expect(meta()).toHaveTextContent(`${MARKET_N + CHAIN_N} 条`);
  });

  it("模型 / 估算类的条目用虚线样式，实测类不用", async () => {
    await renderTerminal();
    await showAll();
    expect(chips("--est").length).toBeGreaterThan(0);
    for (const chip of chips("--est")) expect(chip.getAttribute("aria-label")).toMatch(/模型|估算/);
    const measured = [...chips("")].filter((chip) => /HL (多头|空头)清算位/.test(chip.textContent));
    expect(measured.length).toBeGreaterThan(0);
    for (const chip of measured) expect(chip).not.toHaveClass("lchip--est");
  });

  it("未校准的估算带没有金额，明细里写着校准状态", async () => {
    const user = userEvent.setup();
    await renderTerminal();
    await showAll();
    const chip = within(card()).getAllByRole("button", { name: /大级别带空头清算（模型）/ })[0]!;
    expect(chip.querySelector(".lchip__amt")).toBeNull();
    await user.click(chip);
    expect(within(card()).getByRole("tooltip")).toHaveTextContent("校准状态未校准");
    expect(within(card()).getByRole("tooltip")).not.toHaveTextContent("名义金额");
  });

  it("CEX 估算批次的金额是下限，标签与明细都带「≥」；实测的不带", async () => {
    const user = userEvent.setup();
    await renderTerminal();
    await showAll();
    const chip = within(card()).getAllByRole("button", { name: /批次（估算）/ })[0]!;
    expect(chip.querySelector(".lchip__amt")).toHaveTextContent(/^≥ \$/);
    await user.click(chip);
    expect(within(card()).getByRole("tooltip")).toHaveTextContent(/名义金额≥ \$/);
    const measured = within(card()).getAllByRole("button", { name: /HL (多头|空头)清算位/ })[0]!;
    expect(measured.querySelector(".lchip__amt")).toHaveTextContent(/^\$/);
  });

  it("标题栏分别给出两侧的更新时间", async () => {
    await renderTerminal();
    const head = card().querySelector(".panel__actions")!;
    expect(head).toHaveTextContent(/行情侧.*\d{2}:\d{2}.*链上侧.*\d{2}:\d{2}/);
  });

  it("类别撞名时照常显示并记一条告警日志", async () => {
    const clash = { ...chain, payload: { ...chain.payload, categories: [...chain.payload.categories, market.payload.categories[0]!] } };
    await renderTerminal({ chain_ladder: clash });
    const warning = getRecentLogs().find((entry) => entry.event === "ladder.category_conflict");
    expect(warning).toMatchObject({ level: "warn", ctx: { ids: ["structure"] } });
  });
});

describe("价格梯度图 · 只有一块", () => {
  it("链上侧没有数据：只画行情侧，并说明缺了什么", async () => {
    await renderTerminal({ chain_ladder: null });
    await showAll();
    expect(meta()).toHaveTextContent(`${MARKET_N} 条`);
    expect(within(card()).getByRole("note")).toHaveTextContent("链上侧暂无数据：计算节点还没有推送过，当前只显示行情侧。");
    expect(within(toggles()).queryByRole("button", { name: /HL 清算密集位/ })).not.toBeInTheDocument();
    expect(card()).not.toHaveTextContent("现价、桶宽与视野以行情侧为准");
  });

  it("行情侧没有数据：用链上侧自己的现价、桶宽与视野画", async () => {
    await renderTerminal({ ladder: null });
    expect(within(card()).getByTestId("ladder-price-row")).toHaveTextContent("97,405.00快照价");
    expect(within(card()).getByRole("note")).toHaveTextContent("行情侧暂无数据：计算节点还没有推送过，当前只显示链上侧。");
    await showAll();
    expect(meta()).toHaveTextContent(`${CHAIN_N} 条`);
    expect(within(toggles()).queryByRole("button", { name: /成交量分布/ })).not.toBeInTheDocument();
  });

  it("链上侧加载失败：行情侧照常，写明原因并可单独重试", async () => {
    const user = userEvent.setup();
    const { services } = await renderTerminal({ chain_ladder: new ApiError(500, "internal") });
    const note = within(card()).getByRole("note");
    expect(note).toHaveTextContent("链上侧加载失败：服务器返回错误（500 internal），稍后会自动重试。当前只显示行情侧。");
    services.replies.chain_ladder = { status: "ok", envelope: chain, etag: '"c"' };
    await user.click(within(note).getByRole("button", { name: "重试" }));
    await showAll();
    expect(meta()).toHaveTextContent(`${MARKET_N + CHAIN_N} 条`);
    expect(within(card()).queryByRole("note")).not.toBeInTheDocument();
  });

  it("链上侧还在路上：先画行情侧，标题栏标「加载中」，不在正文里插说明", async () => {
    const services = fakeServices();
    services.startSync = () => () => undefined;
    renderWithApp(<TerminalPage />, { services });
    await screen.findByText("正在加载价格梯度数据…");
    await act(async () => {
      await services.blockStore.refresh("ladder");
    });
    expect(within(card()).getByText("加载中").closest(".sides__item")).toHaveTextContent("链上侧加载中");
    expect(within(card()).queryByRole("note")).not.toBeInTheDocument();
    expect(within(card()).getAllByTestId("ladder-bucket").length).toBeGreaterThan(5);
  });

  it("两块都没有：整张卡显示一次「暂无数据」；一侧出错时优先显示能重试的那个", async () => {
    const first = await renderTerminal({ ladder: null, chain_ladder: null });
    expect(within(card()).getAllByText("暂无数据")).toHaveLength(1);
    first.unmount();
    await renderTerminal({ ladder: null, chain_ladder: new ApiError(500, "internal") });
    expect(within(card()).getByRole("alert")).toHaveTextContent("数据加载失败");
    expect(within(card()).getByRole("button", { name: "重试" })).toBeInTheDocument();
  });
});

describe("价格梯度图 · 块过期", () => {
  it("只有链上侧过期：标在链上侧、只压暗链上侧的条目，整张卡不压暗", async () => {
    await renderTerminal({ chain_ladder: { ...chain, generated_ms: T0 - 240_000 } });
    expect(card()).not.toHaveClass("panel--stale");
    const status = within(card()).getAllByRole("status").find((el) => el.textContent.includes("数据过期"));
    expect(status!.closest(".sides__item")).toHaveTextContent("链上侧");
    expect(within(card()).getByRole("note")).toHaveTextContent(/链上侧数据过期（最后更新于 5 分钟前），对应条目已压暗/);
    expect(chips("--stale").length).toBeGreaterThan(0);
    for (const chip of chips("--stale")) expect(chip.getAttribute("aria-label")).toMatch(/数据过期$/);
    const fresh = [...chips("")].find((chip) => chip.textContent.includes("裸 POC"))!;
    expect(fresh).not.toHaveClass("lchip--stale");
    expect(within(toggles()).getByRole("button", { name: /HL 清算密集位/ })).toHaveClass("is-stale");
  });

  it("只有行情侧过期：压暗的是行情侧", async () => {
    await renderTerminal({ ladder: { ...market, generated_ms: T0 - 240_000 } });
    expect(within(card()).getByRole("note")).toHaveTextContent("行情侧数据过期");
    expect(within(toggles()).getByRole("button", { name: /成交量分布/ })).toHaveClass("is-stale");
    expect(within(toggles()).getByRole("button", { name: /HL 清算密集位/ })).not.toHaveClass("is-stale");
  });

  it("两侧都过期：整张卡压暗，两侧各有标记，不再逐条压暗", async () => {
    await renderTerminal({ nowMs: T0 + 200_000 });
    expect(card()).toHaveClass("panel--stale");
    expect(within(card()).getAllByText("数据过期")).toHaveLength(2);
    expect(chips("--stale")).toHaveLength(0);
    expect(within(card()).queryByRole("note")).not.toBeInTheDocument();
  });

  it("一侧缺失、另一侧过期：整张卡压暗，同时说明缺了哪一侧", async () => {
    await renderTerminal({ chain_ladder: null, nowMs: T0 + 200_000 });
    expect(card()).toHaveClass("panel--stale");
    expect(within(card()).getByRole("note")).toHaveTextContent("链上侧暂无数据");
  });

  it("只是延迟：标题栏标出，不压暗", async () => {
    await renderTerminal({ chain_ladder: { ...chain, generated_ms: FIXTURE_NOW_MS - 100_000 } });
    expect(within(card()).getByText("数据延迟").closest(".sides__item")).toHaveTextContent("链上侧");
    expect(chips("--stale")).toHaveLength(0);
    expect(within(card()).queryByRole("note")).not.toBeInTheDocument();
  });

  it("过期之后恢复推送：标记与压暗都撤掉", async () => {
    const { services } = await renderTerminal({ chain_ladder: { ...chain, generated_ms: T0 - 240_000 } });
    services.replies.chain_ladder = { status: "ok", envelope: chain, etag: '"new"' };
    await act(async () => {
      await services.blockStore.refresh("chain_ladder");
    });
    expect(within(card()).queryByText("数据过期")).not.toBeInTheDocument();
    expect(chips("--stale")).toHaveLength(0);
  });
});
