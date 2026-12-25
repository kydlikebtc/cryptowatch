import { describe, expect, it } from "vitest";

import { APP_CONFIG } from "../../config.ts";
import type { DataHealth } from "../../contract/index.ts";
import { blockFixture } from "../../test/fixtures.ts";
import { downSourcesFor, sourceInfo, sourceTagText } from "./sourceCards.ts";

const NOW = 1_797_674_400_000;
/** 两侧的块都在这一刻生成。 */
const AT = { market: NOW, chain: NOW };
const LIMITS = APP_CONFIG.health;
const { sourceDownMs } = LIMITS;
const MINUTE = 60_000;

function down(source: string, agoMs: number | null = sourceDownMs + 1): DataHealth {
  return { source, ok: false, last_ok_ms: agoMs === null ? null : NOW - agoMs, latency_ms: null, error: "连接超时" };
}

function ok(source: string): DataHealth {
  return { source, ok: true, last_ok_ms: NOW - 1_000, latency_ms: 20, error: null };
}

const labels = (rows: readonly { readonly label: string }[]) => rows.map((row) => row.label);

/** 两个服务会上报的全部数据源：新增来源时这里和映射表要一起加。 */
const MARKET_SOURCES = [
  ...["binance.rest", "binance.ws", "binance_coinm.rest", "bybit.rest", "bybit.ws", "okx.rest", "okx.ws"],
  ...["coinbase.rest", "coinbase.ws", "hyperliquid.rest", "deribit.rest", "defillama.rest"],
  ...["binance.liq.ws", "bybit.liq.ws", "binance.lsratio", "bybit.lsratio"],
  ...["qqq.rest", "bitview.rest", "bea.rest", "fed.web", "bls.web", "market.backfill", "market.trade_fill"],
];
const CHAIN_SOURCES = [
  ...["hyperliquid.info", "hyperliquid.ws", "hyperliquid.leaderboard", "market.db", "relay.ingest", "chain.prune"],
  ...["binance.futures_data", "bybit.v5", "okx.v5", "binance.big.ws", "bybit.big.ws", "okx.big.ws"],
];

describe("数据源 → 卡片的映射", () => {
  it.each([
    ...MARKET_SOURCES.map((source) => ["market", source] as const),
    ...CHAIN_SOURCES.map((source) => ["chain", source] as const),
  ])("%s 侧的 %s 有映射", (side, source) => {
    expect(sourceInfo(side, source)).not.toBeNull();
  });

  it("样例里出现的每个数据源都有映射", () => {
    const missing = [
      ...blockFixture("market").payload.data_health.map((row) => ["market", row.source] as const),
      ...blockFixture("hl_positions").payload.data_health.map((row) => ["chain", row.source] as const),
    ].filter(([side, source]) => sourceInfo(side, source) === null);
    expect(missing).toEqual([]);
  });
});

describe("downSourcesFor", () => {
  it("只标用到这个数据源的卡片", () => {
    const health = { market: [down("bybit.rest"), ok("okx.rest")], chain: [] };
    expect(labels(downSourcesFor("funding", health, AT, LIMITS))).toEqual(["Bybit"]);
    expect(labels(downSourcesFor("basis", health, AT, LIMITS))).toEqual(["Bybit"]);
    expect(downSourcesFor("spot", health, AT, LIMITS)).toEqual([]);
    expect(downSourcesFor("options", health, AT, LIMITS)).toEqual([]);
  });

  it("失败但距上次成功还不到时限：不标，免得一次失败就闪", () => {
    const health = { market: [down("bybit.rest", sourceDownMs)], chain: [] };
    expect(downSourcesFor("funding", health, AT, LIMITS)).toEqual([]);
  });

  it("两侧各按自己那一块的生成时刻算：一侧停更时，另一侧照常判断", () => {
    const health = { market: [down("bybit.rest", MINUTE)], chain: [down("hyperliquid.info", MINUTE)] };
    const later = NOW + sourceDownMs;
    const flagged = (at: { readonly market: number; readonly chain: number }) =>
      (["funding", "hlPositions"] as const).map((card) => labels(downSourcesFor(card, health, at, LIMITS)));
    expect(flagged(AT)).toEqual([[], []]);
    expect(flagged({ market: NOW, chain: later })).toEqual([[], ["Hyperliquid"]]);
    expect(flagged({ market: later, chain: NOW })).toEqual([["Bybit"], []]);
  });

  it("那一侧还没有数据：没有东西可标", () => {
    expect(downSourcesFor("funding", { market: [], chain: [] }, { market: null, chain: null }, LIMITS)).toEqual([]);
  });

  it.each([
    ["market", "deribit.rest", "options", 5],
    ["market", "defillama.rest", "macro", 60],
    ["market", "fed.web", "macro", 24 * 60],
    ["market", "market.backfill", "structure", 60],
    ["chain", "bybit.v5", "cexTilt", 5],
    ["chain", "hyperliquid.leaderboard", "hlCoverage", 60],
  ] as const)("%s 侧的 %s 隔一阵才取一次：只错过一轮不标，连错两轮才标", (side, source, card, everyMin) => {
    const at = (agoMs: number) => ({ market: [], chain: [], [side]: [down(source, agoMs)] });
    const missedOne = everyMin * MINUTE + sourceDownMs;
    const missedTwo = 2 * everyMin * MINUTE + sourceDownMs;
    expect(downSourcesFor(card, at(missedOne + 1), AT, LIMITS)).toEqual([]);
    expect(downSourcesFor(card, at(missedTwo), AT, LIMITS)).toEqual([]);
    expect(downSourcesFor(card, at(missedTwo + 1), AT, LIMITS)).toHaveLength(1);
  });

  it("Coinbase 断开标到 KPI 条（CB 溢价）；合成三所成交量的卡片都标 Bybit", () => {
    const cb = { market: [down("coinbase.rest")], chain: [] };
    expect(labels(downSourcesFor("kpi", cb, AT, LIMITS))).toEqual(["Coinbase"]);
    const bybit = { market: [down("bybit.rest")], chain: [] };
    for (const card of ["wave", "range", "structure"] as const) {
      expect(labels(downSourcesFor(card, bybit, AT, LIMITS))).toEqual(["Bybit"]);
    }
  });

  it("三所 OI 任一家断开：主战区全景图的 OI 合计与四象限跟着停住，标到全景图上", () => {
    for (const source of ["binance.futures_data", "bybit.v5", "okx.v5"]) {
      const health = { market: [], chain: [down(source, 4 * sourceDownMs)] };
      expect(downSourcesFor("panorama", health, AT, LIMITS)).toHaveLength(1);
    }
  });

  it("从未成功过的不标：服务刚启动时每个来源都是这样，由顶部告警条说明", () => {
    const health = { market: [down("bybit.rest", null)], chain: [] };
    expect(downSourcesFor("funding", health, AT, LIMITS)).toEqual([]);
  });

  it("状态正常但很久没有新数据（每小时才取一次的来源）：不标", () => {
    const slow = { ...ok("defillama.rest"), last_ok_ms: NOW - 3_000_000 };
    expect(downSourcesFor("macro", { market: [slow], chain: [] }, AT, LIMITS)).toEqual([]);
  });

  it("同一家的两个接口都断了只写一次名字，明细两条都在", () => {
    const health = { market: [down("bybit.rest"), down("bybit.ws")], chain: [] };
    const [row, ...rest] = downSourcesFor("oi", health, AT, LIMITS);
    expect(rest).toEqual([]);
    expect(row?.label).toBe("Bybit");
    expect(row?.sources.map((source) => source.source)).toEqual(["bybit.rest", "bybit.ws"]);
  });

  it("链上侧的数据源标到链上卡片；两侧同名的来源各算各的", () => {
    const health = { market: [], chain: [down("binance.futures_data", 4 * sourceDownMs), down("hyperliquid.info")] };
    expect(labels(downSourcesFor("cexTilt", health, AT, LIMITS))).toEqual(["币安"]);
    expect(labels(downSourcesFor("hlPositions", health, AT, LIMITS))).toEqual(["Hyperliquid"]);
    expect(downSourcesFor("oi", health, AT, LIMITS)).toEqual([]);
  });

  it("映射表里没有的新来源不影响卡片", () => {
    expect(downSourcesFor("oi", { market: [down("somewhere.new")], chain: [] }, AT, LIMITS)).toEqual([]);
  });
});

describe("sourceTagText", () => {
  const rows = (...names: readonly string[]) => names.map((label) => ({ label, sources: [] }));

  it("一两家直接点名，再多就只说几家", () => {
    expect(sourceTagText(rows("Bybit"))).toBe("数据源异常：Bybit");
    expect(sourceTagText(rows("Bybit", "OKX"))).toBe("数据源异常：Bybit、OKX");
    expect(sourceTagText(rows("币安", "Bybit", "OKX"))).toBe("数据源异常：3 家");
  });
});
