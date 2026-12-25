import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "../data/http.ts";
import { parseEnvelope } from "../contract/index.ts";
import { rawLegacyFixture, squeezeFixture } from "../test/fixtures.ts";
import { fakeServices, renderWithApp } from "../test/render.tsx";
import { AT, MIN, banner, go, renderReplay, snapshotOf } from "../test/replay.tsx";
import { trapped } from "../test/trapped.ts";
import { SqueezePage } from "./SqueezePage.tsx";

const fixture = squeezeFixture();

async function renderReady(options: Parameters<typeof fakeServices>[0] = {}) {
  const services = fakeServices(options);
  const view = renderWithApp(<SqueezePage />, { services, route: "/squeeze" });
  await screen.findByRole("region", { name: "筛选总榜" });
  return { ...view, services };
}

function boardRows(): HTMLElement[] {
  const board = screen.getByRole("region", { name: "筛选总榜" });
  return within(board).getAllByTestId("candidate-row");
}

function firstSym(): string {
  return within(boardRows()[0]!).getAllByRole("link")[0]!.textContent;
}

describe("妖币页 · 状态", () => {
  it("加载中", async () => {
    const services = fakeServices();
    services.startSync = () => () => undefined;
    renderWithApp(<SqueezePage />, { services, route: "/squeeze" });
    expect(await screen.findByText("正在加载妖币雷达数据…")).toBeInTheDocument();
  });

  it("503 no_data：说明计算节点还没有产出", async () => {
    renderWithApp(<SqueezePage />, { services: fakeServices({ squeeze: null }), route: "/squeeze" });
    expect(await screen.findByText("暂无数据")).toBeInTheDocument();
    expect(screen.getByText(/计算节点还没有推送过妖币雷达数据/)).toBeInTheDocument();
  });

  it("出错：显示原因并可重试", async () => {
    const user = userEvent.setup();
    const services = fakeServices({ squeeze: new ApiError(500, "internal") });
    renderWithApp(<SqueezePage />, { services, route: "/squeeze" });
    expect(await screen.findByText("数据加载失败")).toBeInTheDocument();
    expect(screen.getByText(/500 internal/)).toBeInTheDocument();
    services.replies.squeeze = { status: "ok", envelope: fixture, etag: '"x"' };
    await user.click(screen.getByRole("button", { name: "重试" }));
    expect(await screen.findByRole("region", { name: "筛选总榜" })).toBeInTheDocument();
  });

  it("本轮没有任何入围标的", async () => {
    const empty = {
      ...fixture,
      payload: { ...fixture.payload, candidates: [], dual: [], unpaired: [], signals: [], stage_stats: [], stage_perf: [] },
    };
    await renderReady({ squeeze: empty });
    expect(screen.getByText("本轮没有入围标的")).toBeInTheDocument();
    expect(screen.getByText("下一轮扫描完成后会自动更新。")).toBeInTheDocument();
    expect(screen.getByText("本轮没有两所同时上榜的标的")).toBeInTheDocument();
    expect(screen.getByText("暂无 OI 正增长的标的")).toBeInTheDocument();
    expect(screen.getByText("暂无负费率的高分标的")).toBeInTheDocument();
    expect(screen.getByText("暂无信号记录")).toBeInTheDocument();
  });
});

describe("妖币页 · 概览", () => {
  it("页头显示规则版本、更新时间与本轮错误", async () => {
    await renderReady();
    const header = screen.getByTestId("squeeze-header");
    expect(header).toHaveTextContent("规则v0.3");
    expect(header).toHaveTextContent("1 分钟前");
    expect(header).toHaveTextContent("每 10 分钟");
    expect(within(header).getByText("本轮 1 条采集错误")).toBeInTheDocument();
    expect(header).toHaveTextContent("多空比接口超时");
  });

  it("KPI 条的六个指标", async () => {
    await renderReady();
    const kpi = screen.getByRole("region", { name: "关键指标" });
    const cell = (name: string) => within(kpi).getByRole("group", { name });
    expect(cell("扫描覆盖")).toHaveTextContent("810");
    expect(cell("扫描覆盖")).toHaveTextContent("币安 542");
    expect(cell("扫描覆盖")).toHaveTextContent("OKX 268");
    expect(cell("扫描覆盖")).toHaveTextContent("深扫 271");
    expect(cell("双所重合")).toHaveTextContent("5");
    expect(cell("双所重合")).toHaveTextContent("强共振 2");
    expect(cell("S 级")).toHaveTextContent("3");
    expect(cell("S 级")).toHaveTextContent("隐蔽蓄力");
    expect(cell("A 级")).toHaveTextContent("3");
    expect(cell("暴拉 / 负费率")).toHaveTextContent("3/13");
    expect(cell("头号标的")).toHaveTextContent("ZEPH");
    expect(cell("头号标的")).toHaveTextContent("100");
    expect(within(cell("头号标的")).getByRole("link", { name: /ZEPH/ })).toHaveAttribute(
      "href",
      "https://www.binance.com/zh-CN/futures/ZEPHUSDT",
    );
  });
});

describe("妖币页 · 筛选总榜", () => {
  it("默认按总分降序列出全部候选，合约名外链到交易页", async () => {
    await renderReady();
    const rows = boardRows();
    expect(rows).toHaveLength(16);
    const link = within(rows[0]!).getByRole("link", { name: /ZEPH/ });
    expect(link).toHaveAttribute("href", "https://www.binance.com/zh-CN/futures/ZEPHUSDT");
    expect(link).toHaveAttribute("target", "_blank");
    expect(link.getAttribute("rel")).toContain("noopener");
    expect(link.getAttribute("rel")).toContain("noreferrer");
    expect(rows[0]).toHaveTextContent("主升暴拉");
    expect(rows[0]).toHaveTextContent("+58.40%");
    expect(rows[0]).toHaveTextContent("−0.182%");
    expect(rows[0]).toHaveTextContent("$412.5M");
    expect(rows[0]).toHaveTextContent("本所无现货");
    expect(screen.getByText("16 / 16")).toBeInTheDocument();
  });

  it("缺失的数据显示占位符而不是 0", async () => {
    await renderReady();
    const quill = boardRows().find((row) => row.textContent.includes("QUILL"))!;
    const cells = within(quill).getAllByRole("cell");
    expect(cells.some((c) => c.textContent === "—")).toBe(true);
  });

  it("按交易所筛选", async () => {
    const user = userEvent.setup();
    await renderReady();
    await user.click(screen.getByRole("radio", { name: "OKX" }));
    expect(boardRows()).toHaveLength(8);
    expect(screen.getByText("8 / 16")).toBeInTheDocument();
    await user.click(screen.getByRole("radio", { name: "币安" }));
    expect(boardRows()).toHaveLength(8);
  });

  it("按阶段筛选（可多选、可取消）", async () => {
    const user = userEvent.setup();
    await renderReady();
    const filters = screen.getByRole("group", { name: "阶段" });
    await user.click(within(filters).getByRole("checkbox", { name: /隐蔽蓄力/ }));
    expect(boardRows()).toHaveLength(3);
    await user.click(within(filters).getByRole("checkbox", { name: /刚点火/ }));
    expect(boardRows()).toHaveLength(6);
    await user.click(within(filters).getByRole("checkbox", { name: /隐蔽蓄力/ }));
    expect(boardRows()).toHaveLength(3);
  });

  it("仅本所无现货与最低分", async () => {
    const user = userEvent.setup();
    await renderReady();
    await user.click(screen.getByRole("checkbox", { name: "仅本所无现货" }));
    expect(boardRows()).toHaveLength(7);
    const minScore = screen.getByRole("spinbutton", { name: "最低分" });
    await user.clear(minScore);
    await user.type(minScore, "90");
    expect(boardRows()).toHaveLength(2);
  });

  it("搜索代码；没有结果时可一键清除筛选", async () => {
    const user = userEvent.setup();
    await renderReady();
    await user.type(screen.getByRole("searchbox", { name: "搜索代码" }), "zzz");
    expect(screen.getByText("没有符合筛选条件的标的")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "清除筛选" }));
    expect(boardRows()).toHaveLength(16);
  });

  it("点击列头排序并切换方向", async () => {
    const user = userEvent.setup();
    await renderReady();
    const board = screen.getByRole("region", { name: "筛选总榜" });
    const scoreHeader = within(board).getByRole("columnheader", { name: /总分/ });
    expect(scoreHeader).toHaveAttribute("aria-sort", "descending");

    await user.click(within(board).getByRole("button", { name: /费率/ }));
    expect(within(board).getByRole("columnheader", { name: /费率/ })).toHaveAttribute("aria-sort", "ascending");
    expect(scoreHeader).toHaveAttribute("aria-sort", "none");
    expect(firstSym()).toContain("EMBER");

    await user.click(within(board).getByRole("button", { name: /费率/ }));
    expect(within(board).getByRole("columnheader", { name: /费率/ })).toHaveAttribute("aria-sort", "descending");
    expect(firstSym()).toContain("PYRE");
  });

  it("展开一行可看到触发条件与操作提示", async () => {
    const user = userEvent.setup();
    await renderReady();
    const row = boardRows()[0]!;
    await user.click(within(row).getByRole("button", { name: "展开 ZEPH 详情" }));
    const detail = screen.getByTestId("candidate-detail");
    expect(detail).toHaveTextContent("盘面结构 +32：本所无现货，费率 4h 一结");
    expect(detail).toHaveTextContent("已进入加速段，逆势做空风险极高");
    expect(detail).toHaveTextContent("双所强共振");
    await user.click(within(row).getByRole("button", { name: "收起 ZEPH 详情" }));
    expect(screen.queryByTestId("candidate-detail")).not.toBeInTheDocument();
  });
});

describe("妖币页 · 双所比对与排行", () => {
  it("双所比对列出每个标的的标签与两所数据", async () => {
    await renderReady();
    const dual = screen.getByRole("region", { name: "双所比对" });
    const rows = within(dual).getAllByTestId("dual-row");
    expect(rows).toHaveLength(5);
    const lumo = rows.find((row) => row.textContent.includes("LUMO"))!;
    expect(lumo).toHaveTextContent("双所强共振");
    expect(lumo).toHaveTextContent("−0.021%");
    expect(lumo).toHaveTextContent("−0.015%");
    expect(lumo).toHaveTextContent("−0.006");
    expect(within(lumo).getByRole("link", { name: "LUMOUSDT" })).toHaveAttribute(
      "href",
      "https://www.binance.com/zh-CN/futures/LUMOUSDT",
    );
    expect(within(lumo).getByRole("link", { name: "LUMO-USDT-SWAP" })).toBeInTheDocument();
  });

  it("48h OI 暴增榜按增幅降序", async () => {
    await renderReady();
    const panel = screen.getByRole("region", { name: "48h OI 暴增 Top18" });
    expect(panel).toHaveTextContent("按 48 小时持仓价值增幅，含涨价");
    const items = within(panel).getAllByRole("listitem");
    expect(items).toHaveLength(12);
    expect(items[0]).toHaveTextContent("ZEPH");
    expect(items[0]).toHaveTextContent("+142.0%");
  });

  it("逼空火药桶只收负费率的高分标的", async () => {
    await renderReady();
    const panel = screen.getByRole("region", { name: "逼空火药桶 Top20" });
    const items = within(panel).getAllByRole("listitem");
    expect(items).toHaveLength(11);
    expect(items[0]).toHaveTextContent("ZEPH");
    expect(items[0]).toHaveTextContent("−0.182%");
    // PYRE 两所只是代号相同：币安那个是正费率，不收；OKX 那个是负费率，收。
    const pyre = items.filter((item) => item.textContent.includes("PYRE"));
    expect(pyre).toHaveLength(1);
    expect(within(pyre[0]!).getByTitle("OKX")).toBeInTheDocument();
  });
});

describe("妖币页 · 标签页", () => {
  it("默认显示信号归因：多窗口的阶段表现与信号列表", async () => {
    await renderReady();
    expect(screen.getByRole("tab", { name: "信号归因" })).toHaveAttribute("aria-selected", "true");
    const panel = screen.getByRole("tabpanel");
    const perf = within(panel).getByRole("table", { name: "近 90 日阶段表现" });
    expect(within(perf).getAllByRole("row")).toHaveLength(5);
    const signals = within(panel).getByRole("table", { name: "信号列表" });
    expect(within(signals).getAllByTestId("signal-row")).toHaveLength(16);
    expect(within(signals).getAllByText("未到期").length).toBeGreaterThan(4);
    expect(within(signals).getAllByText("无法回填")).toHaveLength(1);
    expect(signals).toHaveTextContent("−18.27%");
  });

  it("切到 6 因子逻辑：渲染服务端下发的规则", async () => {
    const user = userEvent.setup();
    await renderReady();
    await user.click(screen.getByRole("tab", { name: "6 因子逻辑" }));
    const panel = screen.getByRole("tabpanel");
    for (const label of ["盘面结构", "中小盘换手", "OI 暴增", "费率与基差", "筹码背离", "基因与洗盘"]) {
      expect(within(panel).getByRole("heading", { name: new RegExp(label) })).toBeInTheDocument();
    }
    expect(panel).toHaveTextContent("本所无现货 +20");
    expect(panel).toHaveTextContent("≥ 80% +26");
    expect(panel).toHaveTextContent("24h 涨幅 ≥ 40%");
    expect(panel).toHaveTextContent("双所负费共振");
    expect(panel).toHaveTextContent("总分封顶 100");
    expect(panel).toHaveTextContent("规则版本 v0.3");
    expect(panel).toHaveTextContent("只在标的进入非观察阶段时记一条，停留期间不重复记");
    expect(panel).toHaveTextContent("中断不超过 30 分钟仍算连续停留");
  });

  it("支持键盘方向键切换标签", async () => {
    const user = userEvent.setup();
    await renderReady();
    screen.getByRole("tab", { name: "信号归因" }).focus();
    await user.keyboard("{ArrowRight}");
    await waitFor(() => {
      expect(screen.getByRole("tab", { name: "6 因子逻辑" })).toHaveAttribute("aria-selected", "true");
    });
    await user.keyboard("{ArrowLeft}");
    expect(screen.getByRole("tab", { name: "信号归因" })).toHaveAttribute("aria-selected", "true");
  });
});

describe("妖币页 · 一个分区出错不连累别的", () => {
  const { candidates, dual, signals } = fixture.payload;
  const REGIONS = ["关键指标", "筛选总榜", "双所比对", "48h OI 暴增 Top18", "逼空火药桶 Top20", "复盘与规则"];
  const BROKEN = "这张卡显示出错了";
  /** 哪些分区照常：找不到、或内容换成了出错提示的都不算。 */
  const working = () =>
    REGIONS.filter((name) => screen.queryByRole("region", { name })?.textContent.includes(BROKEN) === false);

  beforeEach(() => {
    vi.spyOn(console, "error").mockImplementation(() => undefined);
  });

  // 前两种在画出标题栏之前就出错，由外层接住；后三种错在内容区，由 Panel 自己接住，标题还在。
  it.each([
    ["候选的 trigger_hits", { candidates: [trapped(candidates[0]!, "trigger_hits"), ...candidates.slice(1)] }, ["筛选总榜"]],
    ["双所的 cross_prio", { dual: [trapped(dual[0]!, "cross_prio"), ...dual.slice(1)] }, ["关键指标", "双所比对"]],
    ["双所的 cross_tag", { dual: [trapped(dual[0]!, "cross_tag"), ...dual.slice(1)] }, ["双所比对"]],
    ["候选的 inst_id", { candidates: [trapped(candidates[0]!, "inst_id"), ...candidates.slice(1)] }, ["筛选总榜", "48h OI 暴增 Top18", "逼空火药桶 Top20"]],
    ["信号的 price", { signals: [trapped(signals[0]!, "price"), ...signals.slice(1)] }, ["复盘与规则"]],
  ])("%s 读不了：其他分区照常，来了好数据自动恢复", async (_, part, down) => {
    const services = fakeServices({ squeeze: { ...fixture, payload: { ...fixture.payload, ...part } } });
    renderWithApp(<SqueezePage />, { services, route: "/squeeze" });
    expect(await screen.findAllByText(BROKEN)).toHaveLength(down.length);
    expect(working()).toEqual(REGIONS.filter((name) => !down.includes(name)));
    services.replies.squeeze = { status: "ok", envelope: fixture, etag: '"next"' };
    await act(async () => {
      await services.blockStore.refresh("squeeze");
    });
    expect(screen.queryByText(BROKEN)).not.toBeInTheDocument();
    expect(working()).toEqual(REGIONS);
  });
});

describe("妖币页 · 历史回放", () => {
  const legacy = parseEnvelope("squeeze", rawLegacyFixture("squeeze-1.0"));
  const replayButton = () => screen.findByRole("button", { name: "回放" });

  it("页头有回放入口：进去看当时的榜单，后退回到实时", async () => {
    const user = userEvent.setup();
    const { calls } = renderReplay({ route: "/squeeze" });
    await screen.findByRole("region", { name: "筛选总榜" });
    await user.click(await replayButton());
    expect(await banner()).toHaveTextContent("回放中");
    expect(await screen.findByRole("region", { name: "筛选总榜" })).toBeInTheDocument();
    expect(calls("squeeze")).toHaveLength(1);
    expect(screen.queryByRole("button", { name: "回放" })).not.toBeInTheDocument();
    await act(() => go(-1));
    expect(await replayButton()).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "历史回放" })).not.toBeInTheDocument();
  });

  it("还没有实时数据时也能进：归档里可能有以前的榜单", async () => {
    renderReplay({ route: "/squeeze", services: fakeServices({ squeeze: null }) });
    await screen.findByText("暂无数据");
    expect(await replayButton()).toBeInTheDocument();
  });

  it("那个时刻还没有妖币雷达的归档：明说没有快照", async () => {
    renderReplay({ route: `/squeeze?at=${AT}`, snapshot: () => Promise.resolve({ status: "no_snapshot" }) });
    expect(await screen.findByText("该时刻没有快照")).toBeInTheDocument();
    expect(await banner()).toHaveTextContent("该时刻没有快照：妖币雷达");
  });

  it("当时一个入围的都没有：不说「会自动更新」，那个时刻不会再变", async () => {
    const empty = { ...fixture, payload: { ...fixture.payload, candidates: [], dual: [] } };
    renderReplay({
      route: `/squeeze?at=${AT}`,
      snapshot: (name, atMs) =>
        name === "squeeze"
          ? Promise.resolve({
              status: "ok",
              envelope: { ...empty, generated_ms: atMs - MIN },
              snapshot: { generatedMs: atMs - MIN, lastSeenMs: atMs },
            })
          : snapshotOf(name, atMs),
    });
    expect(await screen.findByText("本轮没有入围标的")).toBeInTheDocument();
    expect(screen.queryByText(/自动更新/)).not.toBeInTheDocument();
  });

  it("升级之前的快照照样能打开：规则按当时的口径说，窗口按当时的时刻判断", async () => {
    const user = userEvent.setup();
    const at = legacy.generated_ms + MIN;
    renderReplay({
      route: `/squeeze?at=${at}`,
      // 现在比那个时刻晚一个月：拿错时钟的话，当时没到期的窗口会全部写成「待回填」。
      services: fakeServices({ nowMs: at + 30 * 24 * 60 * MIN }),
      snapshot: (name, atMs) =>
        name === "squeeze"
          ? Promise.resolve({
              status: "ok",
              envelope: legacy,
              snapshot: { generatedMs: legacy.generated_ms, lastSeenMs: atMs },
            })
          : snapshotOf(name, atMs),
    });
    await screen.findByRole("region", { name: "筛选总榜" });
    expect(screen.getAllByTestId("candidate-row")).toHaveLength(16);
    expect(screen.getByRole("table", { name: "近 7 日阶段统计" })).toBeInTheDocument();
    expect(screen.getAllByText("未到期").length).toBeGreaterThan(4);
    expect(screen.queryByText("待回填")).not.toBeInTheDocument();
    await user.click(screen.getByRole("tab", { name: "6 因子逻辑" }));
    const panel = screen.getByRole("tabpanel");
    expect(panel).toHaveTextContent("规则版本 v0.1");
    expect(panel).toHaveTextContent("停留更久会再记一条");
    expect(panel).not.toHaveTextContent("只在标的进入");
  });
});
