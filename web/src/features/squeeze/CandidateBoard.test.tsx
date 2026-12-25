import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it } from "vitest";

import { parseEnvelope } from "../../contract/index.ts";
import type { SqueezeBlock } from "../../contract/index.ts";
import { setLogSink } from "../../lib/logger.ts";
import { rawLegacyFixture, squeezeFixture } from "../../test/fixtures.ts";
import { renderWithApp } from "../../test/render.tsx";
import { CandidateBoard } from "./CandidateBoard.tsx";
import { BOARD_FILTER_KEY, BOARD_SORT_KEY } from "./useBoardState.ts";

const block = squeezeFixture().payload;
const legacy = parseEnvelope("squeeze", rawLegacyFixture("squeeze-1.0")).payload;

const show = (source: SqueezeBlock = block) => renderWithApp(<CandidateBoard block={source} />);
const board = () => screen.getByRole("region", { name: "筛选总榜" });
const rows = () => within(board()).queryAllByTestId("candidate-row");
const hitSelect = () => screen.getByRole("combobox", { name: "命中条件" });
const rowOf = (sym: string, exchange: string) =>
  rows().find((row) => within(row).queryByRole("link", { name: sym }) && within(row).queryByTitle(exchange))!;

describe("总榜 · 在当前阶段停留多久", () => {
  it("写在阶段徽标旁，悬停给出进入时刻", () => {
    show();
    const lumo = rowOf("LUMO", "币安");
    const stay = within(lumo).getByText("已 27 小时");
    expect(stay.getAttribute("title")).toMatch(/^雷达自 \d\d-\d\d \d\d:\d\d 起看到它处于「隐蔽蓄力」$/);
    expect(rowOf("ZEPH", "OKX")).toHaveTextContent("已 1 小时");
    expect(rowOf("VANTA", "币安")).toHaveTextContent("已 2 天");
  });

  it("没有记录的标的不写，更不写 0", () => {
    show();
    expect(rowOf("PYRE", "OKX")).not.toHaveTextContent(/已 \d|刚进入/);
    expect(within(board()).getByRole("button", { name: "阶段" }).title).toContain("没写时长的，是没有进入时刻的记录");
  });

  it("旧快照整列都没有这一项，其余照常", () => {
    show(legacy);
    expect(rows()).toHaveLength(16);
    expect(board()).not.toHaveTextContent(/已 \d+ (分钟|小时|天)|刚进入/);
  });
});

describe("总榜 · 因子缺数据", () => {
  const quill = () => rowOf("QUILL", "币安");

  it("分数旁写缺几项、分数偏低，悬停与详情写明是哪几项；不缺的不写", async () => {
    const user = userEvent.setup();
    show();
    expect(within(quill()).getByText("缺 3 项，分数偏低")).toHaveAttribute("title", "没取到数据：OI 暴增、费率与基差、筹码背离");
    expect(within(board()).getAllByText(/分数偏低/)).toHaveLength(1);
    await user.click(within(quill()).getByRole("button", { name: "展开 QUILL 详情" }));
    expect(screen.getByTestId("candidate-detail")).toHaveTextContent("没取到数据：OI 暴增、费率与基差、筹码背离。缺的部分按 0 分算，总分偏低。");
  });

  it("旧快照不知道缺没缺：表里不写，详情里说没有记录", async () => {
    const user = userEvent.setup();
    show(legacy);
    expect(board()).not.toHaveTextContent("分数偏低");
    await user.click(within(rows()[0]!).getByRole("button", { name: /展开/ }));
    expect(screen.getByTestId("candidate-detail")).toHaveTextContent("没有记录因子缺不缺数据");
  });
});

describe("总榜 · 价差过大没有配对的标的", () => {
  it("详情里说明两所都上榜、差多少，而不是「只在一所上榜」", async () => {
    const user = userEvent.setup();
    show();
    await user.click(within(rowOf("PYRE", "OKX")).getByRole("button", { name: /展开/ }));
    const detail = screen.getByTestId("candidate-detail");
    expect(detail).toHaveTextContent("两所都上榜，但 OKX 的价格比币安高 137.0%，没有配对。");
    expect(detail).not.toHaveTextContent("只在一所上榜");
    await user.click(within(rowOf("NIMB", "OKX")).getByRole("button", { name: /展开/ }));
    expect(screen.getByTestId("candidate-detail")).toHaveTextContent("只在一所上榜，另一所没上榜或没有这个合约。");
  });

  it("OKX 更便宜时写「低」，不带负号", async () => {
    const user = userEvent.setup();
    show({ ...block, unpaired: block.unpaired.map((row) => ({ ...row, price_diff_pct: -42 })) });
    await user.click(within(rowOf("PYRE", "币安")).getByRole("button", { name: /展开/ }));
    expect(screen.getByTestId("candidate-detail")).toHaveTextContent("OKX 的价格比币安低 42.0%，没有配对。");
  });
});

describe("总榜 · 列头写明口径", () => {
  const hintOf = (name: string) => within(board()).getByRole("button", { name }).title;

  it("4h 写明两种来源；ΔOI 写明含涨跌价；基差写明什么时候不能信", () => {
    show();
    expect(hintOf("4h")).toBe(
      "近 4 小时涨跌幅：优先用雷达自己记下的 4 小时前的价格（相差不超过 15 分钟）；没有时按 4 小时 K 线估算，急涨急跌时会差几个点",
    );
    expect(hintOf("ΔOI 24h")).toBe("OI 24 小时变化，按美元价值算，含价格涨跌");
    expect(hintOf("ΔOI 48h")).toBe("OI 48 小时变化，按美元价值算，含价格涨跌");
    expect(hintOf("基差")).toContain("个别合约的指数只取自己的合约价，这时基差恒接近 0，不能说明没有脱节");
  });
});

describe("总榜 · 改过名的合约", () => {
  const first = block.candidates[0]!;
  const ray = { ...first, exchange: "binance" as const, sym: "RAY", inst_id: "RAYSOLUSDT", is_dual: false };

  it("搜现在的代号、旧代号、合约全名里的一段都找得到；只搜计价币不会全中", async () => {
    const user = userEvent.setup();
    show({ ...block, candidates: [ray, ...block.candidates.slice(1)] });
    const box = screen.getByRole("searchbox", { name: "搜索代码" });
    for (const query of ["ray", "RAYSOL", "raysolusdt"]) {
      await user.clear(box);
      await user.type(box, query);
      expect(rows()).toHaveLength(1);
      expect(rows()[0]).toHaveTextContent("RAY");
    }
    await user.clear(box);
    await user.type(box, "USDT");
    expect(rows()).toHaveLength(0);
  });
});

describe("总榜 · 按命中条件筛选", () => {
  it("选项按因子分组、门槛来自规则；选中后只留命中的标的", async () => {
    const user = userEvent.setup();
    show();
    const group = within(hitSelect()).getByRole("group", { name: "费率与基差" });
    expect(within(group).getAllByRole("option").map((option) => option.textContent)).toEqual([
      "费率 ≤ −0.005%",
      "基差 ≤ −0.35%",
    ]);
    await user.selectOptions(hitSelect(), "基差 ≤ −0.35%");
    expect(rows()).toHaveLength(5);
    await user.selectOptions(hitSelect(), "不限");
    expect(rows()).toHaveLength(16);
  });

  it("可以与别的条件叠加", async () => {
    const user = userEvent.setup();
    show();
    await user.selectOptions(hitSelect(), "费率 ≤ −0.005%");
    await user.click(screen.getByRole("checkbox", { name: "仅本所无现货" }));
    expect(rows().length).toBeGreaterThan(0);
    for (const row of rows()) expect(row).toHaveTextContent("本所无现货");
  });

  it("页面不认识的触发代码也能筛，原样列在「其它」里", async () => {
    const user = userEvent.setup();
    const first = block.candidates[0]!;
    const brandNew = { ...first, trigger_hits: [...first.trigger_hits, { code: "f7.brand_new", score: 3, value: null }] };
    show({ ...block, candidates: [brandNew, ...block.candidates.slice(1)] });
    await user.selectOptions(hitSelect(), "f7.brand_new");
    expect(rows()).toHaveLength(1);
  });

  it("旧快照没有命中条件：停用并说明，存下的这一项暂不生效，回到新快照后恢复", () => {
    const events: string[] = [];
    setLogSink((entry) => events.push(entry.event));
    window.localStorage.setItem(
      BOARD_FILTER_KEY,
      JSON.stringify({ exchange: "all", stages: [], noSpotOnly: false, minScore: 0, hit: "f4.basis" }),
    );
    const first = show(legacy);
    expect(hitSelect()).toBeDisabled();
    expect(hitSelect()).toHaveDisplayValue("旧快照没有这一项");
    expect(rows()).toHaveLength(16);
    expect(board()).not.toHaveTextContent("筛选隐藏了");
    expect(events).toContain("board.hit_filter_ignored");
    first.unmount();
    show();
    expect(hitSelect()).toHaveValue("f4.basis");
    expect(rows()).toHaveLength(5);
  });
});

describe("总榜 · 记住筛选与排序", () => {
  const events: { event: string; ctx: unknown }[] = [];
  beforeEach(() => {
    events.length = 0;
    setLogSink((entry) => events.push({ event: entry.event, ctx: entry.ctx }));
  });

  it("重新打开页面后筛选与排序都还在，并明写隐藏了几个、可一键恢复", async () => {
    const user = userEvent.setup();
    const first = show();
    await user.click(screen.getByRole("radio", { name: "OKX" }));
    await user.click(within(board()).getByRole("button", { name: /费率/ }));
    first.unmount();

    show();
    expect(screen.getByRole("radio", { name: "OKX" })).toBeChecked();
    expect(within(board()).getByRole("columnheader", { name: /费率/ })).toHaveAttribute("aria-sort", "ascending");
    expect(rows()).toHaveLength(8);
    expect(board()).toHaveTextContent("筛选隐藏了 8 个");
    expect(events.map(({ event }) => event)).toContain("board.filter_restored");

    await user.click(screen.getByRole("button", { name: "清除筛选" }));
    expect(rows()).toHaveLength(16);
    expect(board()).not.toHaveTextContent("筛选隐藏了");
    expect(screen.queryByRole("button", { name: "清除筛选" })).not.toBeInTheDocument();
    // 清除筛选不动排序，也写回了存储。
    expect(within(board()).getByRole("columnheader", { name: /费率/ })).toHaveAttribute("aria-sort", "ascending");
    expect(JSON.parse(window.localStorage.getItem(BOARD_FILTER_KEY)!)).toMatchObject({ exchange: "all" });
  });

  it("搜索框是临时查一个代码，不记住；清除筛选时一并清空", async () => {
    const user = userEvent.setup();
    const first = show();
    await user.type(screen.getByRole("searchbox", { name: "搜索代码" }), "ZEPH");
    expect(rows()).toHaveLength(2);
    expect(board()).toHaveTextContent("筛选隐藏了 14 个");
    await user.click(screen.getByRole("button", { name: "清除筛选" }));
    expect(screen.getByRole("searchbox", { name: "搜索代码" })).toHaveValue("");
    await user.type(screen.getByRole("searchbox", { name: "搜索代码" }), "ZEPH");
    first.unmount();
    show();
    expect(rows()).toHaveLength(16);
    expect(window.localStorage.getItem(BOARD_FILTER_KEY) ?? "").not.toContain("ZEPH");
  });

  it("记住的筛选把全部标的都挡住时，也给出恢复按钮", async () => {
    const user = userEvent.setup();
    window.localStorage.setItem(
      BOARD_FILTER_KEY,
      JSON.stringify({ exchange: "okx", stages: ["PUMPING"], noSpotOnly: false, minScore: 0, hit: "f6.dd_7d" }),
    );
    show();
    expect(screen.getByText("没有符合筛选条件的标的")).toBeInTheDocument();
    expect(board()).toHaveTextContent("筛选隐藏了 16 个");
    await user.click(screen.getByRole("button", { name: "清除筛选" }));
    expect(rows()).toHaveLength(16);
  });

  it("存的内容读不懂时用默认值", () => {
    window.localStorage.setItem(BOARD_FILTER_KEY, JSON.stringify({ exchange: "kraken" }));
    window.localStorage.setItem(BOARD_SORT_KEY, JSON.stringify({ key: "moon", dir: "up" }));
    show();
    expect(rows()).toHaveLength(16);
    expect(within(board()).getByRole("columnheader", { name: /总分/ })).toHaveAttribute("aria-sort", "descending");
  });
});
