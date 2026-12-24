import { act, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import type { PriceTick } from "../contract/index.ts";
import { ApiError } from "../data/http.ts";
import { blockFixture } from "../test/fixtures.ts";
import { FIXTURE_NOW_MS, fakeServices, renderWithApp } from "../test/render.tsx";
import { panel, renderTerminal } from "../test/terminal.tsx";
import { TerminalPage } from "./TerminalPage.tsx";

const market = blockFixture("market");
const derivatives = blockFixture("derivatives");
const structure = blockFixture("structure");
const options = blockFixture("options");
const macro = blockFixture("macro");
const T0 = market.generated_ms;

const TICK: PriceTick = { symbol: "BTC", price: 97_433.1, ts_ms: FIXTURE_NOW_MS - 500 };

function kpi(name: string): HTMLElement {
  return within(screen.getByRole("region", { name: "关键指标" })).getByRole("group", { name });
}

describe("终端页 · KPI 条", () => {
  it("现价用实时价并标「实时」；其余指标来自行情块", async () => {
    await renderTerminal({ price: TICK });
    const price = kpi("BTC 现价");
    expect(within(price).getByTestId("live-price")).toHaveTextContent("97,433.10");
    expect(within(price).getByText("实时")).toBeInTheDocument();
    expect(price).toHaveTextContent("+1.84%");
    expect(price).toHaveTextContent("ATR 1h 412.6 · 4h 963.4");
    expect(price).toHaveTextContent("+$18.4");
    expect(kpi("MA55 趋势滤网")).toHaveTextContent("只做多");
    expect(kpi("MA55 趋势滤网")).toHaveTextContent("93,860");
    expect(kpi("期权波动率 DVOL")).toHaveTextContent("51.84");
    expect(kpi("期权波动率 DVOL")).toHaveTextContent("+2.37");
    expect(kpi("做市商 GEX / Flip")).toHaveTextContent("+$33.0M");
    expect(kpi("做市商 GEX / Flip")).toHaveTextContent("正 Gamma 区 · 现价在 Flip 上方");
    expect(kpi("痛点磁吸")).toHaveTextContent("−0.178");
    expect(kpi("痛点磁吸")).toHaveTextContent("12-25 交割 · 剩 5.9 天");
  });

  it("Gamma 区按净 GEX 的符号判定；Flip 只说明现价的相对位置", async () => {
    const withKpi = (gex_m: number | null, gamma_flip: number | null) => ({
      ...market,
      payload: { ...market.payload, options_kpi: { ...market.payload.options_kpi, gex_m, gamma_flip } },
    });
    const gex = () => kpi("做市商 GEX / Flip");

    const negative = await renderTerminal({ market: withKpi(-12.5, 90_000) });
    expect(gex()).toHaveTextContent("负 Gamma 区 · 现价在 Flip 上方");
    negative.unmount();

    const positive = await renderTerminal({ market: withKpi(8, 120_000) });
    expect(gex()).toHaveTextContent("正 Gamma 区 · 现价在 Flip 下方");
    positive.unmount();

    const noFlip = await renderTerminal({ market: withKpi(-3, null) });
    expect(gex()).toHaveTextContent("负 Gamma 区");
    expect(gex()).not.toHaveTextContent("现价在 Flip");
    noFlip.unmount();

    await renderTerminal({ market: withKpi(0, 90_000) });
    expect(gex()).not.toHaveTextContent("Gamma 区");
    expect(gex()).toHaveTextContent("现价在 Flip 上方");
  });

  it("挂载期间登记为实时价的使用者，卸载后注销", async () => {
    const { services, unmount } = await renderTerminal();
    expect(services.priceFeed.retain).toHaveBeenCalled();
    const releases = vi.mocked(services.priceFeed.retain).mock.results;
    unmount();
    for (const result of releases) expect(result.value).toHaveBeenCalledTimes(1);
  });

  it("还没收到实时价：显示行情块里的快照价并注明", async () => {
    await renderTerminal();
    expect(within(kpi("BTC 现价")).getByTestId("live-price")).toHaveTextContent("97,412.50");
    expect(within(kpi("BTC 现价")).getByText("快照价")).toBeInTheDocument();
  });

  it("价格超过 10 秒没更新：显示「价格延迟」", async () => {
    const services = fakeServices({ price: TICK });
    services.clock.nowMs += 10_001;
    renderWithApp(<TerminalPage />, { services });
    const price = await screen.findByRole("group", { name: "BTC 现价" });
    expect(within(price).getByRole("status")).toHaveTextContent("价格延迟");
    expect(within(price).queryByText("实时")).not.toBeInTheDocument();
  });

  it("新价到达后现价立即更新", async () => {
    const { services } = await renderTerminal({ price: TICK });
    act(() => {
      services.priceStore.apply({ ...TICK, price: 98_001, ts_ms: TICK.ts_ms + 1000 });
    });
    expect(within(kpi("BTC 现价")).getByTestId("live-price")).toHaveTextContent("98,001.00");
  });

  it("KPI 条里没有占位卡：评分与 HL 清算磁力都已接入", async () => {
    await renderTerminal();
    expect(kpi("综合评分")).toBeInTheDocument();
    expect(kpi("HL 清算磁力")).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "关键指标" })).not.toHaveTextContent("规划中");
  });

  it("没有痛点磁吸时不显示该卡；空值显示「—」而不是 0", async () => {
    const payload = {
      ...market.payload,
      maxpain_pull: null,
      ma55_bias: null,
      ma55_daily: null,
      ma55_dist_pct: null,
      options_kpi: { dvol: null, skew_25d_7d: null, pc_ratio_oi: null, gex_m: null, gamma_flip: null },
    };
    await renderTerminal({ market: { ...market, payload } });
    expect(screen.queryByRole("group", { name: "痛点磁吸" })).not.toBeInTheDocument();
    expect(kpi("MA55 趋势滤网")).toHaveTextContent("MA55 趋势滤网—MA55 —距离 —");
    expect(kpi("期权波动率 DVOL")).toHaveTextContent("—");
    expect(kpi("做市商 GEX / Flip")).not.toHaveTextContent("Gamma 区");
    expect(kpi("做市商 GEX / Flip")).not.toHaveTextContent("$0");
  });

  it("行情块暂无数据 / 出错 / 延迟 / 过期都有说明", async () => {
    const strip = () => screen.getByRole("region", { name: "关键指标" });
    const first = await renderTerminal({ market: null, price: TICK });
    expect(strip()).toHaveTextContent("行情概览暂无数据");
    expect(within(kpi("BTC 现价")).getByTestId("live-price")).toHaveTextContent("97,433.10");
    first.unmount();

    const second = await renderTerminal({ market: new ApiError(500, "internal") });
    expect(strip()).toHaveTextContent("行情概览加载失败");
    expect(within(kpi("BTC 现价")).getByTestId("live-price")).toHaveTextContent("—");
    second.unmount();

    const third = await renderTerminal({ nowMs: T0 + 100_000 });
    expect(strip()).toHaveTextContent("行情概览数据延迟");
    third.unmount();

    await renderTerminal({ nowMs: T0 + 200_000 });
    expect(strip()).toHaveTextContent("行情概览数据过期");
  });

  it("页头汇总行情服务的数据源健康，异常的列出原因", async () => {
    const first = await renderTerminal();
    const total = market.payload.data_health.length;
    const failing = market.payload.data_health.filter((s) => !s.ok);
    expect(screen.getByText(`${total - failing.length}/${total} 正常`)).toBeInTheDocument();
    first.unmount();

    const broken = market.payload.data_health.map((s, i) =>
      i === 0 ? { ...s, ok: false, error: "超时" } : { ...s, ok: true, error: null },
    );
    await renderTerminal({ market: { ...market, payload: { ...market.payload, data_health: broken } } });
    expect(screen.getByText(`${total - 1}/${total} 正常`)).toBeInTheDocument();
    expect(screen.getByText(/异常：binance\.rest（超时）/)).toBeInTheDocument();
  });
});

describe("终端页 · 卡片状态", () => {
  it("每张卡只看自己的块：衍生品暂无数据时四张衍生品卡各自说明，其余照常", async () => {
    await renderTerminal({ derivatives: null });
    for (const name of ["资金费率", "全所 OI", "现货主动净买卖", "永续基差"]) {
      expect(within(panel(name)).getByText("暂无数据")).toBeInTheDocument();
    }
    expect(within(panel("价格梯度图")).getAllByTestId("ladder-bucket").length).toBeGreaterThan(5);
    expect(within(panel("宏观")).getByText("稳定币总市值")).toBeInTheDocument();
  });

  it("出错的卡显示原因并可重试", async () => {
    const user = userEvent.setup();
    const { services } = await renderTerminal({ options: new ApiError(500, "internal") });
    const card = panel("期权 · Deribit");
    expect(within(card).getByRole("alert")).toHaveTextContent("500 internal");
    services.replies.options = { status: "ok", envelope: options, etag: '"x"' };
    await user.click(within(card).getByRole("button", { name: "重试" }));
    expect(await within(card).findByText("按行权价的 GEX")).toBeInTheDocument();
  });

  it("加载中", async () => {
    const services = fakeServices();
    services.startSync = () => () => undefined;
    renderWithApp(<TerminalPage />, { services });
    expect(await screen.findByText("正在加载价格梯度数据…")).toBeInTheDocument();
  });

  it("延迟：60 秒节奏的块标「数据延迟」，300 秒节奏的期权块仍然新鲜", async () => {
    await renderTerminal({ nowMs: T0 + 100_000 });
    expect(within(panel("资金费率")).getByRole("status")).toHaveTextContent("数据延迟");
    expect(within(panel("价格梯度图")).getAllByRole("status")[0]).toHaveTextContent("数据延迟");
    expect(within(panel("期权 · Deribit")).queryByText("数据延迟")).not.toBeInTheDocument();
    expect(within(panel("宏观")).queryByText("数据延迟")).not.toBeInTheDocument();
  });

  it("过期：卡片标「数据过期」并压暗", async () => {
    await renderTerminal({ nowMs: T0 + 200_000 });
    const card = panel("成交量分布 · 三线");
    expect(within(card).getByText("数据过期")).toBeInTheDocument();
    expect(card).toHaveClass("panel--stale");
    expect(panel("宏观")).not.toHaveClass("panel--stale");
  });

  it("有旧数据时刷新失败：保留内容并标「刷新失败」", async () => {
    const { services } = await renderTerminal();
    services.replies.macro = new ApiError(502, "bad_gateway");
    await act(async () => {
      await services.blockStore.refresh("macro");
    });
    expect(within(panel("宏观")).getByText("刷新失败")).toBeInTheDocument();
    expect(within(panel("宏观")).getByText("稳定币总市值")).toBeInTheDocument();
  });
});

describe("终端页 · 衍生品四卡", () => {
  it("资金费率：四个场所、8h 等效、状态标签与规则版本", async () => {
    await renderTerminal();
    const card = panel("资金费率");
    const rows = within(card).getAllByRole("row").slice(1);
    expect(rows.map((row) => within(row).getByRole("rowheader").textContent)).toEqual([
      "币安",
      "Bybit",
      "OKX",
      "Hyperliquid",
    ]);
    expect(rows[0]).toHaveTextContent("+0.010%");
    expect(rows[0]).toHaveTextContent("8h");
    expect(rows[0]).toHaveTextContent("中性·增仓上行");
    expect(rows[3]).toHaveTextContent("1h");
    expect(rows[3]).toHaveTextContent("偏高·追多加速");
    expect(card).toHaveTextContent("自定基线");
    expect(card).toHaveTextContent("market-rules-v1");
  });

  it("资金费率：历史不足的变化量与状态显示「积累中」，缺失的费率显示「—」", async () => {
    const funding = derivatives.payload.funding.map((row, index) =>
      index === 0
        ? { ...row, rate_8h_pct: null, interval_h: null, d1: null, d4: null, d24: null, state_code: null, state_label: null, tone: null }
        : row,
    );
    await renderTerminal({ derivatives: { ...derivatives, payload: { ...derivatives.payload, funding } } });
    const row = within(panel("资金费率")).getAllByRole("row")[1]!;
    expect(within(row).getAllByText("积累中")).toHaveLength(4);
    expect(within(row).getAllByText("—")).toHaveLength(2);
    expect(row).not.toHaveTextContent("0.000");
  });

  it("全所 OI：六行、归因条与结论；没有成交流的场所注明", async () => {
    await renderTerminal();
    const card = panel("全所 OI");
    const rows = within(card).getAllByRole("row").slice(1);
    expect(rows).toHaveLength(6);
    expect(rows[0]).toHaveTextContent("全所合计");
    expect(rows[0]).toHaveTextContent("204.2K");
    expect(rows[0]).toHaveTextContent("$19.90B");
    expect(rows[0]).toHaveTextContent("+5,774");
    expect(rows[0]).toHaveTextContent("全所净增仓，开多占优");
    expect(within(rows[0]!).getByRole("img")).toHaveAccessibleName(/开多 6,930，平空 2,870，开空 3,670，平多 3,450，不明 1,770/);
    expect(within(rows[5]!).getByText("无成交流")).toBeInTheDocument();
    expect(within(card).getByRole("list", { name: "24h 归因图例" })).toHaveTextContent("开多平空开空平多不明");
  });

  it("全所 OI：合计行的空值显示「—」而不是「积累中」；口径写明合计与变化量怎么算", async () => {
    const oi = derivatives.payload.oi.map((row) =>
      row.venue === "total"
        ? { ...row, oi_btc: null, oi_usd_m: null, d4_btc: null, d24_btc: null, d24_pct: null }
        : row,
    );
    await renderTerminal({ derivatives: { ...derivatives, payload: { ...derivatives.payload, oi } } });
    const card = panel("全所 OI");
    const total = within(card).getAllByRole("row")[1]!;
    expect(total).toHaveTextContent("全所合计");
    const cells = within(total).getAllByRole("cell");
    for (const index of [0, 1, 2, 3, 4]) expect(cells[index]).toHaveTextContent("—");
    expect(total).not.toHaveTextContent("积累中");
    expect(card).toHaveTextContent("合计是当前有数的场所之和");
    expect(card).toHaveTextContent("变化量只在两端是同一组场所时才给");
  });

  it("全所 OI：有成交流的场所归因为空时显示「积累中」，没有成交流的仍注明", async () => {
    const oi = derivatives.payload.oi.map((row) => ({ ...row, flow_24h: null, verdict: null }));
    await renderTerminal({ derivatives: { ...derivatives, payload: { ...derivatives.payload, oi } } });
    const rows = within(panel("全所 OI")).getAllByRole("row").slice(1);
    const flowCell = (index: number) => within(rows[index]!).getAllByRole("cell")[5];
    for (const index of [0, 1, 2, 3, 4]) expect(flowCell(index)).toHaveTextContent("积累中");
    expect(flowCell(5)).toHaveTextContent("无成交流");
  });

  it("现货：两个场所；基线不足与空集中区显示「积累中」", async () => {
    await renderTerminal();
    const card = panel("现货主动净买卖");
    const binance = within(card).getByRole("region", { name: "币安 现货" });
    expect(binance).toHaveTextContent("+1,427");
    expect(binance).toHaveTextContent("97,000–97,500");
    expect(binance).toHaveTextContent("98,500");
    expect(within(binance).getAllByText("持续").length).toBeGreaterThan(0);
    expect(within(binance).getAllByText("新").length).toBeGreaterThan(0);
    const coinbase = within(card).getByRole("region", { name: "Coinbase 现货" });
    // 30 日基线为 null、72h 集中区为空。
    expect(within(coinbase).getAllByText("积累中")).toHaveLength(2);
  });

  it("基差：当前值、各所、z 值、告警与 24h 折线", async () => {
    await renderTerminal();
    const card = panel("永续基差");
    expect(card).toHaveTextContent("+0.0392%");
    expect(card).toHaveTextContent("Bybit +0.0379%");
    expect(card).toHaveTextContent("+0.54");
    expect(card).toHaveTextContent("正常");
    const spark = within(card).getByRole("img");
    expect(spark).toHaveAccessibleName(/基差近 24 小时走势，最低 \+0\.0236%，最高 \+0\.0477%/);
    expect(spark.querySelector("path")?.getAttribute("d")).toMatch(/^M4,/);
    expect(within(card).getByTestId("basis-mean")).toBeInTheDocument();
  });

  it("基差：告警时标出；历史不足时 z 值与折线显示「积累中」", async () => {
    const basis = {
      ...derivatives.payload.basis,
      alert: "super" as const,
      z30: null,
      mean30_pct: null,
      std30_pct: null,
      d1: null,
      d4: null,
      d24: null,
      series_24h: [],
    };
    await renderTerminal({ derivatives: { ...derivatives, payload: { ...derivatives.payload, basis } } });
    const card = panel("永续基差");
    expect(within(card).getByRole("status")).toHaveTextContent("基差强告警");
    expect(card).toHaveTextContent("24h 走势积累中");
    expect(within(card).queryByRole("img")).not.toBeInTheDocument();
    expect(card).toHaveTextContent("积累中 / 积累中 / 积累中");
  });
});

describe("终端页 · 结构 / 期权 / 宏观", () => {
  it("结构：月周日的本期与上期三线、现价位置与裸 POC（距现价按实时价算）", async () => {
    await renderTerminal({ price: { ...TICK, price: 100_000 } });
    const card = panel("成交量分布 · 三线");
    const rows = within(card).getAllByRole("row").slice(1);
    expect(rows.map((row) => within(row).getByRole("rowheader").textContent)).toEqual([
      "本月",
      "上月",
      "本周",
      "上周",
      "本日",
      "上日",
    ]);
    expect(rows[0]).toHaveTextContent("90,250");
    expect(rows[0]).toHaveTextContent("93,400");
    expect(rows[0]).toHaveTextContent("97,050");
    expect(rows[0]).toHaveTextContent("价值区上方");
    expect(rows[0]).toHaveTextContent("2.91M");
    const pocs = within(card).getByRole("list", { name: "裸 POC" });
    expect(within(pocs).getAllByRole("listitem")).toHaveLength(structure.payload.naked_pocs.length);
    expect(pocs).toHaveTextContent("99,850");
    expect(pocs).toHaveTextContent("−0.15%");
    expect(pocs).toHaveTextContent("2 个月前");
    expect(card).toHaveTextContent("币安、Bybit、OKX");
  });

  it("结构：回补不足的周期显示「积累中」；没有裸 POC 时说明", async () => {
    const payload = {
      ...structure.payload,
      naked_pocs: [],
      vp: { ...structure.payload.vp, month: { cur: structure.payload.vp.month.cur, prev: null } },
    };
    await renderTerminal({ structure: { ...structure, payload } });
    const card = panel("成交量分布 · 三线");
    const prevMonth = within(card).getAllByRole("row")[2]!;
    expect(prevMonth).toHaveTextContent("上月积累中");
    expect(card).toHaveTextContent("回看范围内没有未被触及的 POC");
  });

  it("期权：汇总、交割日表、GEX 柱图与做市商假设", async () => {
    await renderTerminal({ price: TICK });
    const card = panel("期权 · Deribit");
    expect(card).toHaveTextContent("51.84");
    expect(card).toHaveTextContent("+$33.0M");
    const rows = within(card).getAllByRole("row").slice(1);
    expect(rows).toHaveLength(options.payload.expiries.length);
    expect(rows[1]).toHaveTextContent("12-25");
    expect(rows[1]).toHaveTextContent("5.9 天");
    expect(rows[1]).toHaveTextContent("45.9%");
    expect(rows[1]).toHaveTextContent("95,000");
    expect(rows[1]).toHaveTextContent("91,284.9 ~ 103,485.5");
    const chart = within(card).getByRole("img", { name: /按行权价的 GEX 柱图，共 15 个行权价/ });
    expect(chart.querySelectorAll("rect")).toHaveLength(15);
    expect(chart.querySelectorAll(".gex__bar--neg").length).toBeGreaterThan(0);
    expect(within(card).getByTestId("gex-marker-flip")).toHaveTextContent("Flip 96,870");
    expect(within(card).getByTestId("gex-marker-price")).toHaveTextContent("现价");
    expect(card).toHaveTextContent(options.payload.dealer_assumption);
    expect(card).toHaveTextContent("market-rules-v1");
  });

  it("期权：空值显示「—」；没有数据时图表与表格各自说明", async () => {
    const payload = {
      ...options.payload,
      dvol: null,
      gex_total_m: null,
      gamma_flip: null,
      expiries: [],
      gex_profile: [],
    };
    await renderTerminal({ options: { ...options, payload } });
    const card = panel("期权 · Deribit");
    expect(card).toHaveTextContent("DVOL—");
    expect(card).toHaveTextContent("暂无交割日数据");
    expect(card).toHaveTextContent("暂无按行权价的 GEX 数据");
    expect(within(card).queryByTestId("gex-marker-flip")).not.toBeInTheDocument();
  });

  it("宏观：可用项显示数值与来源，未接入项明确标注且不显示数值", async () => {
    await renderTerminal();
    const card = panel("宏观");
    const items = within(card).getAllByRole("listitem");
    expect(items).toHaveLength(macro.payload.items.length);
    expect(items[0]).toHaveTextContent("稳定币总市值");
    expect(items[0]).toHaveTextContent("$312.48B");
    expect(items[0]).toHaveTextContent("+0.42%");
    expect(items[0]).toHaveTextContent("来源 DefiLlama");
    expect(within(card).getAllByText("未接入")).toHaveLength(6);
    expect(items[1]).toHaveTextContent("美股现货 ETF 净流未接入—本期未接入：暂无已核实的免费数据源");
  });

  it("宏观：已接入但本轮拉取失败的条目标「暂不可用」", async () => {
    const items = macro.payload.items.map((item, index) =>
      index === 0
        ? { ...item, available: false, value: null, change_7d_pct: null, reason: "DefiLlama 请求超时" }
        : item,
    );
    await renderTerminal({ macro: { ...macro, payload: { ...macro.payload, items } } });
    const first = within(panel("宏观")).getAllByRole("listitem")[0]!;
    expect(first).toHaveTextContent("暂不可用");
    expect(first).toHaveTextContent("DefiLlama 请求超时");
  });
});
