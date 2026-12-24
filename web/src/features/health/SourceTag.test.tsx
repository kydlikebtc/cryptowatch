import { screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { APP_CONFIG } from "../../config.ts";
import type { DataHealth } from "../../contract/index.ts";
import { setLogSink } from "../../lib/logger.ts";
import type { LogEntry } from "../../lib/logger.ts";
import { blockFixture } from "../../test/fixtures.ts";
import { FIXTURE_NOW_MS, fakeServices, renderWithApp } from "../../test/render.tsx";
import { panel, renderTerminal } from "../../test/terminal.tsx";
import { HealthBanner } from "./HealthBanner.tsx";

const market = blockFixture("market");
const hl = blockFixture("hl_positions");
const LONG_AGO = FIXTURE_NOW_MS - 4 * APP_CONFIG.health.sourceDownMs;

/** 把点名的来源改成断开（上次成功在 lastOkMs），其余保持正常。 */
function broken(rows: readonly DataHealth[], names: readonly string[], lastOkMs = LONG_AGO): DataHealth[] {
  return rows.map((row) =>
    names.includes(row.source)
      ? { ...row, ok: false, last_ok_ms: lastOkMs, error: "连接超时" }
      : { ...row, ok: true, error: null },
  );
}

function withMarket(names: readonly string[], lastOkMs?: number) {
  return {
    market: { ...market, payload: { ...market.payload, data_health: broken(market.payload.data_health, names, lastOkMs) } },
  };
}

function withChain(names: readonly string[]) {
  return {
    hl_positions: { ...hl, payload: { ...hl.payload, data_health: broken(hl.payload.data_health, names) } },
  };
}

const TAG = /数据源异常/;

describe("卡片标题上的「数据源异常」", () => {
  it("Bybit 断开：用到它的卡片都标出来，现货与期权不标", async () => {
    await renderTerminal(withMarket(["bybit.rest"]));
    for (const name of ["资金费率", "全所 OI", "永续基差", "成交量分布 · 三线", "4H 动态箱体", "波段状态"]) {
      expect(within(panel(name)).getByText("数据源异常：Bybit")).toHaveAttribute(
        "title",
        expect.stringContaining("上次成功 20 分钟前"),
      );
    }
    expect(within(panel("现货主动净买卖")).queryByText(TAG)).not.toBeInTheDocument();
    expect(within(panel("期权 · Deribit")).queryByText(TAG)).not.toBeInTheDocument();
  });

  it("刚断开不久：卡片先不标", async () => {
    await renderTerminal(withMarket(["bybit.rest"], FIXTURE_NOW_MS - 60_000));
    expect(within(panel("资金费率")).queryByText(TAG)).not.toBeInTheDocument();
  });

  it("链上侧的数据源标到链上卡片", async () => {
    await renderTerminal(withChain(["binance.futures_data"]));
    expect(within(panel("大户倾向 · 比例")).getByText("数据源异常：币安")).toBeInTheDocument();
    expect(within(panel("全所 OI")).queryByText(TAG)).not.toBeInTheDocument();
  });

  it("KPI 条没有标题栏：在下方单独一行说明", async () => {
    await renderTerminal(withMarket(["deribit.rest"]));
    const kpis = screen.getByRole("region", { name: "关键指标" });
    expect(within(kpis).getByText(/数据源异常：Deribit/)).toHaveTextContent("对应指标可能不是最新");
  });
});

describe("顶部告警条", () => {
  it("刚断开不久、卡片还没标的，这里已经写明", async () => {
    const services = fakeServices(withMarket(["bybit.rest"], FIXTURE_NOW_MS - 60_000));
    renderWithApp(<HealthBanner />, { services, route: "/terminal" });
    expect(await screen.findByText(/bybit\.rest：连接超时（上次成功 1 分钟前）/)).toBeInTheDocument();
  });

  it("没登记过的新来源：告警条照样列出，并记一条日志提醒补映射", async () => {
    const entries: LogEntry[] = [];
    setLogSink((entry) => {
      entries.push(entry);
    });
    const extra: DataHealth = { source: "somewhere.new", ok: false, last_ok_ms: LONG_AGO, latency_ms: null, error: "超时" };
    const payload = { ...market.payload, data_health: [...broken(market.payload.data_health, []), extra] };
    renderWithApp(<HealthBanner />, {
      services: fakeServices({ market: { ...market, payload } }),
      route: "/terminal",
    });
    expect(await screen.findByText(/somewhere\.new：超时/)).toBeInTheDocument();
    const logged = entries.filter((entry) => entry.event === "health.source_unmapped");
    expect(logged).toHaveLength(1);
    expect(logged[0]?.ctx).toEqual({ sources: "market:somewhere.new" });
  });

  it("链上服务的数据源异常也列出来", async () => {
    renderWithApp(<HealthBanner />, { services: fakeServices(withChain(["okx.v5"])), route: "/terminal" });
    const total = hl.payload.data_health.length;
    expect(await screen.findByText(`链上数据源异常（1/${total}）`)).toBeInTheDocument();
    expect(screen.getByText(/okx\.v5：连接超时（上次成功 20 分钟前）/)).toBeInTheDocument();
  });
});
