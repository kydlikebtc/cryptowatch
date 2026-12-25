import { fireEvent, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import type { LiqCalibration, LiqEstBlock } from "../../../contract/index.ts";
import { blockFixture } from "../../../test/fixtures.ts";
import { panel } from "../../../test/terminal.tsx";
import { liqEstEnvelope, renderChain } from "../testSupport.ts";
import { LiqEstCard } from "./LiqEstCard.tsx";

const payload = blockFixture("liq_est").payload;

/** 每条带都带上金额：用来验证没校准时页面不会把它显示出来。 */
function withAmounts(status: LiqCalibration["status"]): Partial<LiqEstBlock> {
  return {
    calibration: { status, as_of_ms: 1_797_500_000_000, days: 37, lift: 1.82, spearman: 0.36, progress: null },
    profiles: payload.profiles.map((p) => ({ ...p, bands: p.bands.map((b) => ({ ...b, amount_m: 77.7 })) })),
    swept: payload.swept.map((row) => ({ ...row, model_usd_m: 77.7 })),
  };
}

describe("LiqEstCard", () => {
  it("横幅写明「模型估算 · 未校准」，虚线外框，只给相对强度", async () => {
    await renderChain(<LiqEstCard />);
    const card = panel("清算估算带 · 模型");
    expect(card).toHaveClass("panel--est");
    const banner = screen.getByTestId("liq-est-banner");
    expect(banner).toHaveTextContent("模型估算 · 未校准");
    expect(banner).toHaveTextContent("已积累 3.4 / 30 天实际强平数据");
    expect(banner).toHaveTextContent("没通过：天数不够、大波动日不够");
    expect(banner).toHaveTextContent(/上次尝试 \d\d-\d\d/);
    expect(banner).toHaveClass("ebanner--raw");
    for (const band of screen.getAllByTestId("liq-band")) expect(band).not.toHaveTextContent("$");
    expect(within(card).getByText(/不是真实持仓.*liq-est-rules-v1/)).toBeInTheDocument();
  });

  it.each(["uncalibrated", "stale"] as const)("%s 时即使块里带了金额也不显示", async (status) => {
    await renderChain(<LiqEstCard />, { liq_est: liqEstEnvelope(withAmounts(status)) });
    expect(panel("清算估算带 · 模型")).not.toHaveTextContent("77.7");
    expect(screen.getAllByText("未校准")).toHaveLength(payload.swept.length);
  });

  it("校准过期单独写明", async () => {
    await renderChain(<LiqEstCard />, { liq_est: liqEstEnvelope(withAmounts("stale")) });
    expect(screen.getByTestId("liq-est-banner")).toHaveTextContent("校准已失效");
  });

  it("校准达标后给金额与校准指标", async () => {
    await renderChain(<LiqEstCard />, { liq_est: liqEstEnvelope(withAmounts("calibrated")) });
    const banner = screen.getByTestId("liq-est-banner");
    expect(banner).toHaveTextContent("模型估算 · 已校准");
    expect(banner).toHaveTextContent("1.82 倍");
    expect(banner).not.toHaveClass("ebanner--raw");
    expect(screen.getAllByTestId("liq-band")[0]).toHaveTextContent("约 $77.7M");
    expect(screen.getAllByTestId("swept-band")[0]).toHaveTextContent("约 $77.7M");
  });

  it("两档参数分开列，空头带在现价上方、多头带在下方，条形画斜纹", async () => {
    await renderChain(<LiqEstCard />);
    const short = screen.getByRole("group", { name: "短线带" });
    expect(short).toHaveTextContent("假设杠杆 25× 30%");
    expect(short.textContent).toMatch(/空101,100.*现价 97,412\.5.*多96,400/);
    expect(screen.getByRole("group", { name: "大级别带" })).toHaveTextContent("半衰期 14 天");
    for (const bar of within(short).getAllByRole("img")) {
      expect(bar.querySelector(".cbar__fill")?.getAttribute("fill")).toMatch(/^url\(#/);
    }
  });

  it("输入数据不够时写「积累中」，不画空档", async () => {
    await renderChain(<LiqEstCard />, {
      liq_est: liqEstEnvelope({
        venues_used: [],
        model_share_pct: null,
        profiles: payload.profiles.map((p) => ({ ...p, bands: [], bins: [] })),
        swept: [],
      }),
    });
    expect(screen.getAllByText(/^积累中/)).toHaveLength(2);
    expect(screen.queryByRole("group", { name: "短线带" })).toBeNull();
    expect(screen.queryByText("近期没有估算带被价格扫到")).not.toBeInTheDocument();
  });

  it("没有现价时写原因，不写「没有明显的带」", async () => {
    const profiles = payload.profiles.map((p) => ({ ...p, bands: [], bins: [] }));
    await renderChain(<LiqEstCard />, { liq_est: liqEstEnvelope({ price: null, profiles }) });
    expect(screen.getAllByText("没有现价，暂不出图")).toHaveLength(2);
    expect(screen.queryByText(/没有明显的/)).not.toBeInTheDocument();
  });

  it("只有一档历史不够时，那一档写「积累中」，另一档照常", async () => {
    const [short, major] = payload.profiles;
    const profiles = [short!, { ...major!, bands: [], bins: [], mmr: [] }];
    await renderChain(<LiqEstCard />, { liq_est: liqEstEnvelope({ profiles }) });
    expect(screen.getByRole("group", { name: "大级别带" })).toHaveTextContent(/积累中.*历史/);
    expect(screen.getByRole("group", { name: "大级别带" })).not.toHaveTextContent("没有明显的");
    expect(screen.getByRole("group", { name: "短线带" })).not.toHaveTextContent("积累中");
  });

  it("模型在跑、确实没有带被扫到时才写「近期没有」", async () => {
    await renderChain(<LiqEstCard />, { liq_est: liqEstEnvelope({ swept: [] }) });
    expect(screen.getByText("近期没有估算带被价格扫到")).toBeInTheDocument();
  });

  it("一侧没有带时写明是哪一侧", async () => {
    const profiles = payload.profiles.map((p) => ({ ...p, bands: p.bands.filter((b) => b.side === "long") }));
    await renderChain(<LiqEstCard />, { liq_est: liqEstEnvelope({ profiles }) });
    expect(screen.getAllByText("上方没有明显的空头估算带")).toHaveLength(2);
  });

  it("实际强平含抽样流时写「≥」；没有强平数据不写 0；可以展开", async () => {
    const [row] = payload.swept;
    const swept = Array.from({ length: 8 }, (_, i) => ({ ...row!, ts_ms: row!.ts_ms - i * 60_000 }));
    const none = { ...row!, ts_ms: row!.ts_ms + 60_000, actual_usd_m: null, actual_lower_bound: false };
    await renderChain(<LiqEstCard />, { liq_est: liqEstEnvelope({ swept: [none, ...swept] }) });
    const rows = screen.getAllByTestId("swept-band");
    expect(rows).toHaveLength(6);
    expect(rows[0]).toHaveTextContent("无强平数据");
    expect(rows[1]).toHaveTextContent("≥ $3.6M");
    fireEvent.click(screen.getByRole("button", { name: "显示全部 9 条已扫带" }));
    expect(screen.getAllByTestId("swept-band")).toHaveLength(9);
  });

  it("已扫带的表头写明时间、价位与金额各是什么口径，触屏也点得开", async () => {
    await renderChain(<LiqEstCard />);
    const table = screen.getByRole("table", { name: "已扫的估算带" });
    const heads = within(table).getAllByRole("columnheader");
    expect(heads.map((h) => h.textContent)).toEqual(
      expect.arrayContaining(["时间（开始扫）", "价位（最重一档）", "实际强平"]),
    );
    const actual = heads.find((h) => h.textContent === "实际强平")!;
    expect(actual.title).toContain("从开始扫到扫完，前后各加 5 分钟");
    for (const head of heads.filter((h) => h.title !== "")) {
      expect(head.querySelector(".tip")).toHaveAttribute("aria-description", head.title);
    }
  });

  it("跨桶扫完的带写出扫到几点与整段价位，一个桶扫完的不写", async () => {
    await renderChain(<LiqEstCard />);
    const rows = screen.getAllByTestId("swept-band");
    const wide = payload.swept.findIndex((row) => row.end_ms !== null && row.end_ms > row.ts_ms);
    expect(wide).toBeGreaterThanOrEqual(0);
    rows.forEach((row, i) => {
      if (i === wide) {
        expect(row).toHaveTextContent(/扫到 \d\d:\d\d/);
        expect(row).toHaveTextContent("96,650 – 96,850");
      } else expect(row).not.toHaveTextContent("扫到");
    });
  });
});
