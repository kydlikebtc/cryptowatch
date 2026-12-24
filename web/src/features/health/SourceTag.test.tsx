import { act, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { APP_CONFIG } from "../../config.ts";
import type { DataHealth } from "../../contract/index.ts";
import { setLogSink } from "../../lib/logger.ts";
import type { LogEntry } from "../../lib/logger.ts";
import { blockFixture } from "../../test/fixtures.ts";
import { fakeServices, renderWithApp } from "../../test/render.tsx";
import { AT, MIN, renderReplay, snapshotOf } from "../../test/replay.tsx";
import type { Loose } from "../../test/replay.tsx";
import { panel, renderTerminal } from "../../test/terminal.tsx";
import { HealthBanner } from "./HealthBanner.tsx";
import { SourceTag } from "./SourceTag.tsx";

const market = blockFixture("market");
const hl = blockFixture("hl_positions");
/** 样例的两块同一刻生成；页面时钟比它晚 1 分钟。 */
const GENERATED = market.generated_ms;
const LONG_AGO = GENERATED - 4 * APP_CONFIG.health.sourceDownMs;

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
        expect.stringContaining("上次成功 21 分钟前"),
      );
    }
    expect(within(panel("现货主动净买卖")).queryByText(TAG)).not.toBeInTheDocument();
    expect(within(panel("期权 · Deribit")).queryByText(TAG)).not.toBeInTheDocument();
  });

  it("刚断开不久：卡片先不标", async () => {
    await renderTerminal(withMarket(["bybit.rest"], GENERATED - MIN));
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

describe("断没断开看快照生成的那一刻，不看页面时钟", () => {
  /** 生成前 5 秒还成功过：只是那一刻恰好失败了一次。 */
  const blip = (generatedMs: number) => {
    const envelope = withMarket(["binance.rest"], generatedMs - 5_000).market;
    return { ...envelope, generated_ms: generatedMs };
  };

  it("生成时刚失败、之后块停更 10 分钟：卡片标过期，不说成数据源断开", async () => {
    await renderTerminal({ market: blip(GENERATED), nowMs: GENERATED + 10 * MIN });
    expect(screen.getByText(/行情概览数据过期/)).toBeInTheDocument();
    expect(screen.queryByText(/数据源异常：币安/)).not.toBeInTheDocument();
  });

  it("回放抽稀过的快照：带着的那次瞬时失败不标到卡片上，告警条也不说成很久没成功", async () => {
    const generatedMs = AT - 50 * MIN;
    const thinned: Loose = (name, atMs) =>
      name === "market"
        ? Promise.resolve({
            status: "ok",
            envelope: blip(generatedMs),
            snapshot: { generatedMs, lastSeenMs: atMs - 30_000 },
          })
        : snapshotOf(name, atMs);
    renderReplay({ snapshot: thinned });
    expect(await screen.findByText(/binance\.rest：连接超时（上次成功 刚刚）/)).toBeInTheDocument();
    await waitFor(() => {
      expect(panel("资金费率").querySelector(".fresh__time")).toBeInTheDocument();
    });
    expect(screen.queryByText(/数据源异常：币安/)).not.toBeInTheDocument();
  });

  it("一直失败、每分钟都来新快照：过了 5 分钟就标", async () => {
    const at = (minutes: number) => ({
      ...withMarket(["bybit.rest"], GENERATED).market,
      generated_ms: GENERATED + minutes * MIN,
    });
    const services = fakeServices({ market: at(0), nowMs: GENERATED });
    renderWithApp(<SourceTag card="funding" />, { services, route: "/terminal" });
    const flaggedAt: number[] = [];
    for (const minutes of [1, 2, 3, 4, 5, 6]) {
      services.clock.nowMs = GENERATED + minutes * MIN;
      services.replies.market = { status: "ok", envelope: at(minutes), etag: `"${minutes}"` };
      await act(async () => {
        await services.blockStore.refresh("market");
      });
      if (screen.queryByText("数据源异常：Bybit") !== null) flaggedAt.push(minutes);
    }
    expect(flaggedAt).toEqual([6]);
  });
});

describe("顶部告警条", () => {
  it("刚断开不久、卡片还没标的，这里已经写明", async () => {
    const services = fakeServices(withMarket(["bybit.rest"], GENERATED - MIN));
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
