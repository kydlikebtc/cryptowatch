import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { P4_BLOCK_NAMES } from "../contract/index.ts";
import { ApiError } from "../data/http.ts";
import { blockFixture, p4Fixture } from "../test/fixtures.ts";
import { panel, renderTerminal } from "../test/terminal.tsx";

/** P4 的卡片接进终端页之后的样子；各卡片自己的细节在各自目录的用例里。 */
const score = blockFixture("score");

function kpiStrip(): HTMLElement {
  return screen.getByRole("region", { name: "关键指标" });
}
function scoreCard(): HTMLElement {
  return within(kpiStrip()).getByRole("group", { name: "综合评分" });
}

describe("终端页 · 评分卡", () => {
  it("进页面就拉评分与体检两个块；评分卡在 KPI 条里，占位卡不再出现", async () => {
    const { services } = await renderTerminal();
    for (const name of P4_BLOCK_NAMES) {
      expect(services.blockStore.getState()[name].status, name).toBe("ready");
    }
    expect(scoreCard()).toHaveTextContent("+38 偏多");
    expect(scoreCard()).toHaveTextContent("实验评分 · 先验等权 · 长历史检验不显著");
    expect(within(kpiStrip()).queryByRole("group", { name: "Scorer 综合评分" })).not.toBeInTheDocument();
  });

  it("「口径与局限」逐句给出随块下发的说明", async () => {
    await renderTerminal();
    await userEvent.click(within(scoreCard()).getByRole("button", { name: "口径与局限" }));
    const dialog = screen.getByRole("dialog", { name: "综合评分：口径与局限" });
    for (const note of score.payload.disclosure.notes) expect(dialog).toHaveTextContent(note);
  });

  it("覆盖不足没有分数时写「数据不足」，不显示 0", async () => {
    const live = { ...score.payload.live, score: null, band: null, band_label: "数据不足", coverage: 0.4, top: [] };
    const payload = { ...score.payload, live, shadow: null, preview: null, history: [], range_30d: null };
    await renderTerminal({ score: { ...score, payload } });
    expect(scoreCard().querySelector(".kpi__value")).toHaveTextContent(/^数据不足$/);
  });

  it("评分块没有数据 / 出错只影响评分卡自己", async () => {
    const first = await renderTerminal({ score: null });
    expect(scoreCard()).toHaveTextContent("暂无数据：计算节点还没有推送过评分");
    expect(within(kpiStrip()).getByRole("group", { name: "MA55 趋势滤网" })).toHaveTextContent("只做多");
    expect(panel("宏观")).toHaveTextContent("稳定币总市值");
    first.unmount();
    await renderTerminal({ score: new ApiError(500, "internal") });
    expect(within(scoreCard()).getByRole("button", { name: "重试" })).toBeInTheDocument();
    expect(within(panel("价格梯度图")).getAllByTestId("ladder-bucket").length).toBeGreaterThan(5);
  });
});

describe("终端页 · 哨兵体检", () => {
  it("进页面后哨兵流自己带上徽标，点开是体检抽屉", async () => {
    await renderTerminal();
    const badge = within(panel("哨兵")).getAllByRole("button", { name: /近 30 日 n=12 · 样本不足/ })[0]!;
    await userEvent.click(badge);
    const dialog = screen.getByRole("dialog", { name: "哨兵体检" });
    expect(within(dialog).getByRole("region", { name: "线上" })).toHaveTextContent("n=12");
    expect(within(dialog).getByRole("region", { name: "回放" })).toHaveTextContent("样本内");
  });

  it("体检块没有数据：哨兵流照常，没有徽标", async () => {
    await renderTerminal({ sentinel_stats: null, chain_sentinels: null });
    const items = within(panel("哨兵")).getAllByTestId("sentinel-item");
    expect(items).toHaveLength(blockFixture("sentinels").payload.events.length);
    expect(within(panel("哨兵")).queryByRole("button", { name: /近 30 日 n=/ })).not.toBeInTheDocument();
  });
});

describe("终端页 · 疑似拐点与宏观的可用态", () => {
  it("疑似拐点给出四个模型与基准率；宏观标出过期条目与下一次重要事件", async () => {
    await renderTerminal({ pivots: p4Fixture("pivots"), macro: p4Fixture("macro") });
    const suspect = within(panel("三级拐点")).getByRole("region", { name: "疑似拐点" });
    expect(within(suspect).getAllByTestId("suspect-model")).toHaveLength(4);
    expect(suspect).toHaveTextContent("1 / 4 个模型触发");
    expect(panel("宏观")).toHaveTextContent("下一重要宏观事件");
    expect(panel("宏观")).toHaveTextContent("链上净实现盈亏");
  });
});

describe("终端页 · 没接回放时", () => {
  it("页头没有回放按钮，页面照常", async () => {
    await renderTerminal();
    expect(screen.queryByRole("button", { name: "回放" })).not.toBeInTheDocument();
  });
});
