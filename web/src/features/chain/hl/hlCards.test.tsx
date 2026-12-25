import { fireEvent, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import type { CostBand } from "../../../contract/index.ts";
import { blockFixture } from "../../../test/fixtures.ts";
import { panel } from "../../../test/terminal.tsx";
import { censusEnvelope, hlCoverage, hlEnvelope, renderChain } from "../testSupport.ts";
import { HlCostBandsCard } from "./HlCostBandsCard.tsx";
import { HlCoverageCard } from "./HlCoverageCard.tsx";
import { HlLiqMapCard } from "./HlLiqMapCard.tsx";
import { HlQuadrantsCard } from "./HlQuadrantsCard.tsx";

const payload = blockFixture("hl_positions").payload;
const liqMap = payload.liq_map!;

describe("HlCoverageCard", () => {
  it("显示覆盖率、状态、分母口径与规则版本", async () => {
    await renderChain(<HlCoverageCard />);
    const card = within(panel("HL 持仓覆盖率 · 实测"));
    expect(card.getByText("79.1%")).toBeInTheDocument();
    expect(card.getByTestId("coverage-state")).toHaveTextContent("覆盖达标");
    expect(card.getByText(/OI 为多空两侧之和/)).toBeInTheDocument();
    expect(card.getByText("7/7 正常")).toBeInTheDocument();
    expect(card.getByText(/hl-calc-rules-v2/)).toBeInTheDocument();
    expect(card.getByTestId("evidence")).toHaveTextContent("实测");
  });

  it("热层地址单列：含暂无仓位的，不写成计入户数的一部分", async () => {
    await renderChain(<HlCoverageCard />);
    const card = within(panel("HL 持仓覆盖率 · 实测"));
    expect(card.getByText("热层地址").closest("[title]")).toHaveAttribute("title", expect.stringContaining("不等于计入户数"));
    expect(card.queryByText("其中热层")).toBeNull();
  });

  it.each([
    ["census", "地址普查中"],
    ["warming", "覆盖积累中"],
    ["degraded", "部分仓位过期"],
  ] as const)("状态 %s 写成「%s」", async (state, label) => {
    await renderChain(<HlCoverageCard />, { hl_positions: hlEnvelope({ coverage: hlCoverage({ state }) }) });
    expect(screen.getByTestId("coverage-state")).toHaveTextContent(label);
  });

  it("覆盖率算不出来时写「—」和原因，不写 0", async () => {
    await renderChain(<HlCoverageCard />, {
      hl_positions: censusEnvelope({ coverage: hlCoverage({ state: "census", pct: null, oi_usd_m: null }) }),
    });
    const card = within(panel("HL 持仓覆盖率 · 实测"));
    expect(card.getByText(/取不到全市场 OI/)).toBeInTheDocument();
    expect(card.queryByText("0.0%")).toBeNull();
    expect(card.getByRole("img", { name: "覆盖率暂时算不出来" })).toBeInTheDocument();
  });

  it("超过 100% 时文字照实写，条形封顶", async () => {
    await renderChain(<HlCoverageCard />, { hl_positions: hlEnvelope({ coverage: hlCoverage({ pct: 101.3 }) }) });
    expect(screen.getByText("101.3%")).toBeInTheDocument();
    const bar = screen.getByRole("img", { name: /被追踪仓位占全市场 OI 的 101.3%/ });
    expect(bar.querySelector(".cbar__fill")).toHaveAttribute("width", "100%");
  });

  it("数据源异常时点名并给出错误", async () => {
    const [first, ...rest] = payload.data_health;
    await renderChain(<HlCoverageCard />, {
      hl_positions: hlEnvelope({ data_health: [{ ...first!, ok: false, error: "HTTP 429" }, ...rest] }),
    });
    expect(screen.getByRole("status")).toHaveTextContent("6/7 正常");
    expect(screen.getByRole("status")).toHaveTextContent("hyperliquid.info（HTTP 429）");
  });
});

describe("HL 覆盖率与成本带的口径文字", () => {
  it("「无强平价」占比写明分母：只在够得上清算地图门槛的仓位里算", async () => {
    await renderChain(<HlCoverageCard />);
    const label = within(panel("HL 持仓覆盖率 · 实测")).getByText("未计入：无强平价");
    expect(label.closest("[title]")).toHaveAttribute("title", expect.stringContaining("名义额够得上清算地图门槛的仓位里"));
  });

  it("成本带写明只列现价附近的：更远处有仓位也不列", async () => {
    await renderChain(<HlCostBandsCard />);
    expect(panel("HL 成本带 · 实测")).toHaveTextContent("只列现价附近、有仓位的价位带");
  });
});

describe("HlLiqMapCard", () => {
  it("画出每一档，并给出两侧密集位的文字表与磁力", async () => {
    await renderChain(<HlLiqMapCard />);
    expect(screen.getAllByTestId("lmap-bar")).toHaveLength(liqMap.bins.length);
    expect(screen.getByTestId("lmap-price")).toHaveTextContent("97,405");
    expect(screen.getByTestId("lmap-zone")).toBeInTheDocument();
    expect(screen.getByTestId("magnet")).toHaveTextContent("偏向上方");
    expect(screen.getByTestId("magnet")).toHaveTextContent("+0.22");
    const below = within(screen.getByRole("table", { name: "下方多头清算密集位" }));
    expect(below.getAllByRole("row")[1]).toHaveTextContent("83,750 – 84,000");
    expect(screen.getByRole("table", { name: "上方空头清算密集位" })).toBeInTheDocument();
    expect(screen.getByText(/不是币安现价.*每档 \$250.*hl-calc-rules-v2/)).toBeInTheDocument();
  });

  it("指向一档时读出明细，鼠标离开后恢复提示，触屏抬手后保留", async () => {
    await renderChain(<HlLiqMapCard />);
    const chart = screen.getByRole("img", { name: /清算地图，共/ });
    vi.spyOn(chart, "getBoundingClientRect").mockReturnValue(new DOMRect(0, 0, 360, 400));
    const read = screen.getByTestId("lmap-read");
    const bar = screen.getAllByTestId("lmap-bar")[0]!.querySelector("rect")!;
    const clientY = Number(bar.getAttribute("y")) + 0.5;
    fireEvent.pointerMove(chart, { clientY });
    expect(read).toHaveTextContent(/待清算 \$.+ 户 · 距标记价/);
    expect(bar).toHaveClass("is-active");
    fireEvent.pointerLeave(chart, { pointerType: "mouse" });
    expect(read).toHaveTextContent("指向或点按图中的条");
    fireEvent.pointerDown(chart, { clientY });
    fireEvent.pointerLeave(chart, { pointerType: "touch" });
    expect(read).toHaveTextContent(/待清算 \$/);
  });

  it("普查阶段不出图，写明原因", async () => {
    await renderChain(<HlLiqMapCard />, { hl_positions: censusEnvelope() });
    expect(screen.getByRole("note")).toHaveTextContent("地址普查中");
    expect(screen.queryByRole("img", { name: /清算地图/ })).toBeNull();
    expect(screen.queryByTestId("magnet")).toBeNull();
  });

  it("覆盖率不足时照常出图，但磁力不下结论", async () => {
    await renderChain(<HlLiqMapCard />, {
      hl_positions: hlEnvelope({
        coverage: hlCoverage({ state: "warming", pct: 48 }),
        liq_map: { ...liqMap, magnet: null },
      }),
    });
    expect(screen.getByTestId("magnet")).toHaveTextContent("覆盖率还不够高");
    expect(screen.queryByTestId("lmap-zone")).toBeNull();
    expect(screen.getAllByTestId("lmap-bar").length).toBeGreaterThan(0);
  });

  it("没有任何达到门槛的仓位时说明，不画空图", async () => {
    await renderChain(<HlLiqMapCard />, {
      hl_positions: hlEnvelope({ liq_map: { ...liqMap, bins: [], magnet: null } }),
    });
    expect(screen.getByText(/以内没有达到门槛的待清算仓位/)).toBeInTheDocument();
    expect(screen.getAllByText("这一侧没有达到门槛的仓位")).toHaveLength(2);
  });
});

describe("HlQuadrantsCard", () => {
  it("四格都写名称、金额、浮盈亏与户数", async () => {
    await renderChain(<HlQuadrantsCard />);
    const tile = within(screen.getByRole("group", { name: "多头浮亏" }));
    expect(tile.getByText("$112.0M")).toBeInTheDocument();
    expect(tile.getByText("4.9%")).toBeInTheDocument();
    expect(tile.getByText("98,000 起")).toBeInTheDocument();
    expect(screen.getByText("+3.32%")).toBeInTheDocument();
    expect(screen.getByText(/规则 hl-calc-rules-v2/)).toBeInTheDocument();
  });

  it("普查阶段为 null 时写原因", async () => {
    await renderChain(<HlQuadrantsCard />, { hl_positions: censusEnvelope() });
    expect(screen.getByRole("note")).toHaveTextContent("地址普查中");
    expect(screen.queryByRole("group", { name: "多头浮盈" })).toBeNull();
  });

  it("某一格没有仓位时占比与集中位写「—」", async () => {
    const quadrants = payload.quadrants!.map((q) =>
      q.id === "long_underwater" ? { ...q, n: 0, ntl_usd_m: 0, upnl_usd_m: 0, share_pct: null, top_band_lo: null } : q,
    );
    await renderChain(<HlQuadrantsCard />, { hl_positions: hlEnvelope({ quadrants }) });
    expect(within(screen.getByRole("group", { name: "多头浮亏" })).getAllByText("—")).toHaveLength(2);
  });
});

describe("HlCostBandsCard", () => {
  it("现价所在带高亮，并给近 1 小时加减仓；户数太少的原班剩仓写「样本不足」", async () => {
    await renderChain(<HlCostBandsCard />);
    const here = screen.getAllByTestId("cost-band").filter((row) => row.classList.contains("is-price"));
    expect(here).toHaveLength(1);
    expect(here[0]).toHaveTextContent("97,000 – 98,000");
    expect(screen.getByTestId("band-flow")).toHaveTextContent("加仓 $20.7M · 减仓 $14.5M");
    expect(screen.getAllByText("样本不足").length).toBeGreaterThan(0);
  });

  it("先显示离现价最近的若干条，可以展开与收起", async () => {
    await renderChain(<HlCostBandsCard />);
    const total = payload.cost_bands!.length;
    expect(screen.getAllByTestId("cost-band")).toHaveLength(13);
    fireEvent.click(screen.getByRole("button", { name: `显示全部 ${total} 条价位带` }));
    expect(screen.getAllByTestId("cost-band")).toHaveLength(total);
    fireEvent.click(screen.getByRole("button", { name: "收起" }));
    expect(screen.getAllByTestId("cost-band")).toHaveLength(13);
  });

  it("普查阶段写原因；近 1 小时没有记录时写「—」", async () => {
    const view = await renderChain(<HlCostBandsCard />, { hl_positions: censusEnvelope() });
    expect(screen.getByRole("note")).toHaveTextContent("地址普查中");
    view.unmount();
    const bands: readonly CostBand[] = payload
      .cost_bands!.filter((band) => band.state_code === "at_price")
      .map((band) => ({ ...band, add_1h_usd_m: null, sub_1h_usd_m: null }));
    await renderChain(<HlCostBandsCard />, { hl_positions: hlEnvelope({ cost_bands: [...bands] }) });
    expect(screen.getByTestId("band-flow")).toHaveTextContent(
      "加减仓暂缺：这一小时里有一段没有持续观测",
    );
  });

  it("没有仓位时写明，不留空表", async () => {
    await renderChain(<HlCostBandsCard />, { hl_positions: hlEnvelope({ cost_bands: [] }) });
    expect(screen.getByText("现价附近没有被追踪的仓位")).toBeInTheDocument();
    expect(screen.queryByRole("table")).toBeNull();
  });
});
