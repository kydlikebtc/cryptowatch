import { act, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { parseEnvelope } from "../../contract/index.ts";
import type { ScoreBlock, ScoreView } from "../../contract/index.ts";
import { ApiError } from "../../data/http.ts";
import { blockFixture, rawLegacyFixture } from "../../test/fixtures.ts";
import { fakeServices, renderWithApp } from "../../test/render.tsx";
import type { FakeOptions } from "../../test/render.tsx";
import { ScoreKpi } from "./ScoreKpi.tsx";

const envelope = blockFixture("score");
const block = envelope.payload;
const NO_SCORE: Partial<ScoreView> = { score: null, band: null, band_label: "数据不足", coverage: 0.49, top: [] };

function withPayload(patch: Partial<ScoreBlock>): FakeOptions {
  return { score: { ...envelope, payload: { ...block, ...patch } } };
}

function withLive(patch: Partial<ScoreView>, more: Partial<ScoreBlock> = {}): FakeOptions {
  return withPayload({ live: { ...block.live, ...patch }, ...more });
}

/** 渲染评分卡；块先拉好（页面订阅了它之后的样子）。 */
async function renderKpi(options: FakeOptions = {}) {
  const services = fakeServices({ nowMs: envelope.generated_ms + 60_000, ...options });
  await act(async () => {
    await services.blockStore.refresh("score");
  });
  const view = renderWithApp(<ScoreKpi />, { services });
  return { ...view, services, card: screen.getByRole("group", { name: "综合评分" }) };
}

async function openDrawer(options: FakeOptions = {}) {
  const user = userEvent.setup();
  const view = await renderKpi(options);
  const button = within(view.card).getByRole("button", { name: "口径与局限" });
  await user.click(button);
  return { ...view, user, button, dialog: screen.getByRole("dialog", { name: "综合评分：口径与局限" }) };
}

describe("评分卡", () => {
  it("分数、分档、状态、覆盖率、近 30 日区间与小时预览都在卡上", async () => {
    const { card } = await renderKpi();
    expect(card).toHaveTextContent("+38");
    expect(card).toHaveTextContent("偏多");
    expect(card).toHaveTextContent("实验评分 · 先验等权 · 长历史检验不显著");
    expect(card).toHaveTextContent("覆盖率 92%");
    expect(card).toHaveTextContent("核心层 95%");
    const range = block.range_30d!;
    expect(card).toHaveTextContent(new RegExp(`近 30 日 .?${Math.abs(range.min)} 至 .?${Math.abs(range.max)}`));
    expect(card).toHaveTextContent("小时预览");
    expect(card).toHaveTextContent("+41 偏多");
  });

  it("近 30 日区间带上格数：只有几格时一眼看得出来；悬停的百分位同样写明", async () => {
    const first = await renderKpi();
    expect(first.card).toHaveTextContent(`· ${block.history.length} 格`);
    first.unmount();
    for (const n of [1, 8]) {
      const { card, unmount } = await renderKpi(withPayload({ history: block.history.slice(-n) }));
      const range = within(card).getByText(/近 30 日/);
      expect(range).toHaveTextContent(new RegExp(`近 30 日 .+ 至 .+ · ${n} 格$`));
      expect(range).toHaveAttribute("title", expect.stringContaining(`${n} 个正式分数的第 10–90 百分位`));
      unmount();
    }
  });

  it("没有分数时显示「数据不足」与覆盖率，不出现 0 分", async () => {
    const { card } = await renderKpi(withLive(NO_SCORE, { range_30d: null, history: [], preview: null }));
    expect(card.querySelector(".kpi__value")).toHaveTextContent(/^数据不足$/);
    expect(card).toHaveTextContent("覆盖率 49%");
    expect(card).toHaveTextContent("近 30 日 还没有正式分数");
  });

  it("正式格上没有小时预览；预览自己数据不足时照实写", async () => {
    const first = await renderKpi(withPayload({ preview: null }));
    expect(first.card).not.toHaveTextContent("小时预览");
    first.unmount();
    const preview = { as_of_ms: block.preview!.as_of_ms, score: null, band: null, coverage: 0.3 };
    const { card } = await renderKpi(withPayload({ preview }));
    expect(card).toHaveTextContent(/小时预览 .* 数据不足/);
  });

  it("拥挤冲突只作提示，原句显示", async () => {
    const reason = "分档偏多，而资金费率（加权）处在历史第 95 百分位（≥ 90）：多头一侧偏拥挤";
    const { card } = await renderKpi(withLive({ conflict: { active: true, reason } }));
    expect(within(card).getByRole("note")).toHaveTextContent(`拥挤提示：${reason}`);
    expect(card).toHaveTextContent("+38");
  });

  it("延迟与过期看得出来", async () => {
    const at = (minutes: number) => ({ nowMs: envelope.generated_ms + minutes * 60_000 });
    const delayed = await renderKpi(at(100));
    expect(within(delayed.card).getByRole("status")).toHaveTextContent("数据延迟");
    delayed.unmount();
    const { card } = await renderKpi(at(200));
    expect(within(card).getByRole("status")).toHaveTextContent("数据过期");
  });

  it("手里有旧数据、刷新失败：数据照常显示并打标", async () => {
    const { services, card } = await renderKpi();
    services.replies.score = new ApiError(500, "server_error", "服务器错误");
    await act(async () => {
      await services.blockStore.refresh("score");
    });
    expect(card).toHaveTextContent("+38");
    expect(within(card).getByRole("status")).toHaveTextContent("刷新失败");
  });
});

describe("评分卡没有数据时", () => {
  it("服务端还没有这个块", async () => {
    const { card } = await renderKpi({ score: null });
    expect(card).toHaveTextContent("暂无数据");
    expect(within(card).queryByRole("button", { name: "口径与局限" })).toBeNull();
  });

  it("加载失败可以重试", async () => {
    const user = userEvent.setup();
    const { card, services } = await renderKpi({ score: new ApiError(500, "server_error", "服务器错误") });
    expect(card).toHaveTextContent("加载失败");
    services.replies.score = { status: "ok", envelope, etag: '"x"' };
    await user.click(within(card).getByRole("button", { name: "重试" }));
    expect(await screen.findByText(/^\+38/)).toBeVisible();
  });

  it("还没拉到时是加载中", () => {
    renderWithApp(<ScoreKpi />);
    expect(screen.getByRole("group", { name: "综合评分" })).toHaveTextContent("正在加载评分");
  });
});

describe("口径与局限抽屉", () => {
  it("披露句逐句原样；版本、哈希、因子集与上线天数齐全", async () => {
    const { dialog } = await openDrawer();
    const notes = within(dialog).getByRole("region", { name: "请先读这几句" });
    expect(within(notes).getAllByRole("listitem").map((item) => item.textContent)).toEqual(block.disclosure.notes);
    const about = within(dialog).getByRole("region", { name: "版本与依据" });
    for (const text of [
      `scorer_v0_1 · ${block.live.config_hash} · 因子集 factors-v1`, "factors-v2（线上版本用的是 factors-v1", "42 天", "实验评分 · 先验等权 · 长历史检验不显著",
      "24 小时 IC −0.017", "权重是预设的", "权重不是试出来的", "未核对",
    ]) {
      expect(about).toHaveTextContent(text);
    }
  });

  it("回测定权版：样本、留出集 IC、检验过的假设数", async () => {
    const trained = { from_ms: Date.UTC(2023, 0, 1), to_ms: Date.UTC(2026, 5, 30), run_id: "fit-x" };
    const options = withLive({ status: "calibrated", trained }, {
      disclosure: {
        ...block.disclosure,
        sample: { span_days: 1276, n_bars: 7656, n_eff: 1276 },
        ic: { window_h: 24, value: 0.041, t_adj: 2.13, n_eff: 60 },
        hypotheses_tested: 90,
        holdout_checked: true,
      },
    });
    const { dialog } = await openDrawer(options);
    const about = within(dialog).getByRole("region", { name: "版本与依据" });
    expect(about).toHaveTextContent("1,276 天 · 7,656 个正式格 · 有效样本 1,276");
    expect(about).toHaveTextContent("24 小时窗口 +0.041（t 2.13，N_eff 60）");
    expect(about).toHaveTextContent("90 个");
    expect(about).toHaveTextContent("已核对");
    expect(about).toHaveTextContent("fit-x");
  });

  it("每个因子都有一行：原始值、标准化、得分、级别、基线与缺数据原因", async () => {
    const { dialog } = await openDrawer();
    const scored = within(dialog).getByRole("table", { name: "计分因子" });
    const watch = within(dialog).getByRole("table", { name: "只观察、不计分" });
    expect(within(scored).getAllByRole("row")).toHaveLength(1 + 19);
    expect(within(watch).getAllByRole("row")).toHaveLength(1 + block.factors.length - 19);
    const spot = within(scored).getByRole("row", { name: /^现货净买 24h/ });
    expect(spot).toHaveTextContent("+10 / 10");
    expect(spot).toHaveTextContent("核心 · A");
    const funding = within(scored).getByRole("row", { name: /^资金费率/ });
    expect(funding).toHaveTextContent("历史口径不同");
    expect(funding).toHaveTextContent("2,190（回灌 83%）");
    expect(within(scored).getByRole("row", { name: /^稳定币市值/ })).toHaveTextContent("许可未确认，不计");
    const missing = block.factors.filter((row) => row.reason === "not_connected").length;
    expect(within(dialog).getAllByText("暂无读数（未接入，或刚换规则版本）")).toHaveLength(missing);
  });

  it("持仓类因子写明只算 Bybit，比值写明分子分母各是哪家；别的因子不加", async () => {
    const { dialog } = await openDrawer();
    const scopes: Readonly<Record<string, string>> = {
      P_oi_chg_4h: "持仓只算 Bybit",
      P_oi_chg_24h: "持仓只算 Bybit",
      P_oi_px_quadrant: "持仓只算 Bybit",
      P_oi_to_vol: "Bybit 持仓 ÷ 币安成交额",
    };
    for (const [id, text] of Object.entries(scopes)) {
      expect(dialog.querySelector(`th[title^="${id} "]`), id).toHaveTextContent(text);
    }
    expect(within(dialog).getAllByText(/只算 Bybit|Bybit 持仓/)).toHaveLength(Object.keys(scopes).length);
  });

  it("因子表多一列长历史检验：方向相反与不显著都有文字，表上方有图例", async () => {
    const { dialog } = await openDrawer();
    const scored = within(dialog).getByRole("table", { name: "计分因子" });
    expect(within(scored).getAllByRole("columnheader").at(-1)).toHaveTextContent("长历史检验");
    expect(within(scored).getByRole("row", { name: /^现货净买 24h/ })).toHaveTextContent("方向相反24h IC −0.052 · 15/18 折同号");
    expect(within(scored).getByRole("row", { name: /^资金费率/ })).toHaveTextContent("支持");
    expect(within(scored).getAllByText("不显著").length).toBeGreaterThan(0);
    expect(within(dialog).getAllByText("未检验").length).toBeGreaterThan(0);
    expect(within(dialog).getByRole("region", { name: /^计分因子/ })).toHaveTextContent("方向相反：显著，但与预设方向相反");
  });

  it("旧快照：没有的数据写未知，不显示 0；没有图例、补算曲线与对照表", async () => {
    const legacy = parseEnvelope("score", rawLegacyFixture("score-1.0"));
    const { dialog, card } = await openDrawer({ score: legacy });
    expect(card).toHaveTextContent("实验评分 · 先验等权 · 长历史检验未知");
    expect(within(dialog).getAllByText("未知")).toHaveLength(legacy.payload.factors.length);
    expect(dialog).not.toHaveTextContent("折同号");
    expect(dialog).not.toHaveTextContent("事后补算");
    expect(within(dialog).queryByRole("table", { name: "线上与影子对照" })).toBeNull();
    // 各版绑定的因子集也不知道：只写因子表的那一套，不拿它冒充
    expect(dialog).not.toHaveTextContent(/因子集 factors/);
    expect(dialog).toHaveTextContent(`因子表${legacy.payload.factor_set_version}`);
    expect(within(dialog).getByRole("region", { name: "影子版本" })).toHaveTextContent("没有与线上版本的对照");
  });

  it("页面自己的文案不再说「未经回测」；随块下发的说明照原句显示", async () => {
    const notes = ["权重与方向是预设的，不是由回测定的。"];
    await openDrawer(withPayload({ disclosure: { ...block.disclosure, notes } }));
    expect(document.body.textContent).not.toMatch(/未经回测|没有做过回测|没有经过回测/);
    expect(document.body).toHaveTextContent(notes[0]!);
  });

  it("影子对照：两版并排、写明第几天，样本不足 30 只给个数", async () => {
    const { dialog } = await openDrawer();
    const shadow = within(dialog).getByRole("region", { name: "影子版本" });
    expect(shadow).toHaveTextContent("并行第 24 天 / 60 天");
    expect(shadow).toHaveTextContent("样本内：权重就是在这段历史上定的");
    const table = within(shadow).getByRole("table", { name: "线上与影子对照" });
    expect(within(table).getAllByRole("columnheader").map((th) => th.textContent)).toEqual([
      "指标", "线上scorer_v0_1", "影子scorer_v1_0",
    ]);
    expect(within(table).getByRole("row", { name: /^顺向 24 小时平均收益/ })).toHaveTextContent("−0.08%样本不足 30");
    expect(shadow).toHaveTextContent("不能当作显著性证明");
  });

  it("影子版本单独一节，写明不影响线上分数；没有影子就没有这一节", async () => {
    const first = await openDrawer();
    const shadow = within(first.dialog).getByRole("region", { name: "影子版本" });
    expect(shadow).toHaveTextContent(`scorer_v1_0 · ${block.shadow!.config_hash} · 因子集 factors-v2`);
    expect(shadow).toHaveTextContent("+18 偏多");
    expect(shadow).toHaveTextContent("不影响线上分数");
    first.unmount();
    const { dialog } = await openDrawer(withPayload({ shadow: null, shadow_track: null }));
    expect(within(dialog).queryByRole("region", { name: "影子版本" })).toBeNull();
    expect(dialog).not.toHaveTextContent(/影子|并行第/);
  });

  it("曲线给出文字说明；没有历史时说明原因", async () => {
    const first = await openDrawer();
    const label = within(first.dialog).getByRole("img", { name: /近 30 日正式分数/ }).getAttribute("aria-label");
    expect(label).toContain("180 个正式格");
    expect(label).toContain("另有 60 个事后补算的格");
    expect(first.dialog).toHaveTextContent("第 10–90 百分位");
    first.unmount();
    const { dialog } = await openDrawer(withPayload({ history: [], range_30d: null, replayed: [] }));
    expect(within(dialog).queryByRole("img")).toBeNull();
    expect(dialog).toHaveTextContent("还没有正式分数");
  });

  it("补算的分数用虚线单独画，注明是事后补算，不进最低最高", async () => {
    const first = await openDrawer();
    const chart = within(first.dialog).getByRole("img", { name: /近 30 日正式分数/ });
    expect(chart.querySelectorAll(".scorecard__line--replayed")).toHaveLength(1);
    expect(first.dialog).toHaveTextContent("虚线是事后补算的 60 个正式格");
    expect(first.dialog).toHaveTextContent("当时并没有发布过这些分数");
    const range = block.range_30d!;
    expect(first.dialog).toHaveTextContent(new RegExp(`最低最高 .?${Math.abs(range.min)} 至 .?${Math.abs(range.max)}`));
    first.unmount();
    const { dialog } = await openDrawer(withPayload({ replayed: [] }));
    expect(within(dialog).getByRole("img").querySelector(".scorecard__line--replayed")).toBeNull();
    expect(dialog).not.toHaveTextContent("事后补算");
  });

  it("只有补算、还没有正式分数：画出补算，并说明没有正式分数", async () => {
    const { dialog } = await openDrawer(withPayload({ history: [], range_30d: null }));
    const chart = within(dialog).getByRole("img", { name: /还没有正式分数；另有 60 个事后补算/ });
    expect(chart.querySelectorAll(".scorecard__line:not(.scorecard__line--replayed)")).toHaveLength(0);
    expect(dialog).toHaveTextContent("近 30 日还没有正式分数");
  });

  it("没有非零得分时不留空表", async () => {
    const { dialog } = await openDrawer(withLive(NO_SCORE));
    expect(within(dialog).getByRole("region", { name: "贡献最大的因子" })).toHaveTextContent("没有非零得分");
  });

  it("按 Esc 关闭，焦点回到打开它的按钮", async () => {
    const { user, button } = await openDrawer();
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(button).toHaveFocus();
  });

  it("不用「预测」「准确率」「胜率保证」一类说法", async () => {
    await openDrawer();
    expect(document.body.textContent).not.toMatch(/预测(?!费率)|准确率|胜率保证/);
  });
});
