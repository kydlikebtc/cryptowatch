import type { DataHealth } from "../../contract/index.ts";
import type { SourceSide } from "../terminal/sides.ts";

/**
 * 数据源 → 用到它的卡片。块照常生成时，少了一家数据源从卡片上看不出来，所以要标在卡片标题上。
 * 只列直接用到的卡片：一家的数据经过几道计算才间接影响到的不列，否则满屏都是标记。
 */
export type CardId =
  | "kpi"
  | "panorama"
  | "wave"
  | "range"
  | "ladder"
  | "pivots"
  | "sentinels"
  | "funding"
  | "oi"
  | "basis"
  | "spot"
  | "hlCoverage"
  | "hlPositions"
  | "hlSmartFlow"
  | "cexBatches"
  | "cexTilt"
  | "liqEst"
  | "structure"
  | "options"
  | "macro";

export interface SourceInfo {
  /** 给用户看的名字。 */
  readonly label: string;
  /** 空数组是有意的：断了不影响任何卡片（理由写在旁边）。 */
  readonly cards: readonly CardId[];
  /** 平时隔多久取一次（服务端默认配置）；每分钟都取、或一直连着的不写。 */
  readonly everyMs?: number;
}

const FIVE_MINUTES = 300_000;
const HOURLY = 3_600_000;
const DAILY = 86_400_000;

type SourceMap = ReadonlyMap<string, SourceInfo>;

/** 行情服务（market 块的 data_health）。 */
const MARKET: SourceMap = new Map<string, SourceInfo>([
  [
    "binance.rest",
    {
      label: "币安",
      cards: [
        ...(["kpi", "wave", "range", "ladder", "pivots", "sentinels"] as const),
        ...(["funding", "oi", "basis", "spot", "structure"] as const),
      ],
    },
  ],
  // 只供实时价：断了自动改用接口轮询，价格旁自己会标「价格延迟」。
  ["binance.ws", { label: "币安", cards: [] }],
  ["binance.liq.ws", { label: "币安强平", cards: ["sentinels", "kpi"] }],
  ["binance.lsratio", { label: "币安多空比", cards: ["kpi"], everyMs: FIVE_MINUTES }],
  ["binance_coinm.rest", { label: "币安币本位", cards: ["oi"] }],
  ["bybit.rest", { label: "Bybit", cards: ["wave", "range", "funding", "oi", "basis", "structure"] }],
  ["bybit.ws", { label: "Bybit", cards: ["oi"] }],
  ["bybit.liq.ws", { label: "Bybit 强平", cards: ["sentinels", "kpi"] }],
  ["bybit.lsratio", { label: "Bybit 多空比", cards: ["kpi"], everyMs: FIVE_MINUTES }],
  ["okx.rest", { label: "OKX", cards: ["wave", "range", "funding", "oi", "basis", "structure"] }],
  ["okx.ws", { label: "OKX", cards: ["oi"] }],
  ["coinbase.rest", { label: "Coinbase", cards: ["kpi", "spot"] }],
  ["coinbase.ws", { label: "Coinbase", cards: ["spot"] }],
  ["hyperliquid.rest", { label: "Hyperliquid", cards: ["funding", "oi"] }],
  ["deribit.rest", { label: "Deribit", cards: ["options", "ladder", "kpi", "wave"], everyMs: FIVE_MINUTES }],
  ["defillama.rest", { label: "DefiLlama", cards: ["macro"], everyMs: HOURLY }],
  ["qqq.rest", { label: "纳指行情", cards: ["macro", "wave"], everyMs: HOURLY }],
  ["bitview.rest", { label: "Bitview", cards: ["macro"], everyMs: HOURLY }],
  ["bea.rest", { label: "美国经济分析局日程", cards: ["macro"], everyMs: DAILY }],
  ["fed.web", { label: "美联储日程", cards: ["macro"], everyMs: DAILY }],
  ["bls.web", { label: "美国劳工统计局日程", cards: ["macro"], everyMs: DAILY }],
  ["market.backfill", { label: "历史补数", cards: ["structure", "spot"], everyMs: HOURLY }],
  // 只补过去缺的主动买卖量；眼下的数据断了由上面两条 Coinbase 报。
  ["market.trade_fill", { label: "Coinbase 成交回补", cards: [] }],
]);

/** 用到三所持仓量的链上卡片；全景图的 OI 合计与四象限要三所都有数才算。 */
const CEX_OI_CARDS: readonly CardId[] = ["cexBatches", "cexTilt", "panorama"];

/** 链上服务（hl_positions 块的 data_health）。 */
const CHAIN: SourceMap = new Map<string, SourceInfo>([
  [
    "hyperliquid.info",
    {
      label: "Hyperliquid",
      cards: ["hlCoverage", "hlPositions", "hlSmartFlow", "ladder", "sentinels", "panorama", "kpi"],
    },
  ],
  ["hyperliquid.ws", { label: "Hyperliquid 成交流", cards: ["hlSmartFlow", "sentinels"] }],
  ["hyperliquid.leaderboard", { label: "Hyperliquid 榜单", cards: ["hlCoverage"], everyMs: HOURLY }],
  ["market.db", { label: "行情库", cards: ["panorama", "cexBatches", "liqEst"] }],
  ["binance.futures_data", { label: "币安", cards: CEX_OI_CARDS, everyMs: FIVE_MINUTES }],
  ["bybit.v5", { label: "Bybit", cards: CEX_OI_CARDS, everyMs: FIVE_MINUTES }],
  ["okx.v5", { label: "OKX", cards: CEX_OI_CARDS, everyMs: FIVE_MINUTES }],
  ["binance.big.ws", { label: "币安大单", cards: ["panorama", "sentinels"] }],
  ["bybit.big.ws", { label: "Bybit 大单", cards: ["panorama", "sentinels"] }],
  ["okx.big.ws", { label: "OKX 大单", cards: ["panorama", "sentinels"] }],
  // 推送不出去时所有链上块都会停更，各卡片自己会标「数据过期」。
  ["relay.ingest", { label: "推送通道", cards: [] }],
  // 服务自己的后台清理超期没做成：只是库会变大，读数不受影响。
  ["chain.prune", { label: "后台清理", cards: [] }],
]);

const MAPS: Readonly<Record<SourceSide, SourceMap>> = { market: MARKET, chain: CHAIN };
const SIDES: readonly SourceSide[] = ["market", "chain"];

/** 查一个数据源；映射表里没有（新增了来源忘了登记）时为 null，只在顶部告警条里出现。 */
export function sourceInfo(side: SourceSide, source: string): SourceInfo | null {
  return MAPS[side].get(source) ?? null;
}

export type HealthBySide = Readonly<Record<SourceSide, readonly DataHealth[]>>;

/** 每一侧的健康记录是哪一刻生成的（信封的 generated_ms）；那一侧还没有数据时为 null。 */
export type GeneratedBySide = Readonly<Record<SourceSide, number | null>>;

/** 上报了却没登记在映射表里的来源，写成「哪一侧:来源名」。 */
export function unmappedSources(health: HealthBySide): readonly string[] {
  return SIDES.flatMap((side) =>
    health[side].filter((row) => sourceInfo(side, row.source) === null).map((row) => `${side}:${row.source}`),
  );
}

/** 断开的一家：同一家的几个接口合在一起，只点一次名。 */
export interface DownSource {
  readonly label: string;
  readonly sources: readonly DataHealth[];
}

/** 多久没成功算断开；取自 APP_CONFIG.health。 */
export interface DownLimits {
  readonly sourceDownMs: number;
  readonly sourceMissedRounds: number;
}

/**
 * 失败、且到生成快照的那一刻，距上次成功已超过时限。从未成功过的不判（服务刚启动时每个来源都是这样），由顶部告警条说明。
 * 不能拿页面时钟算：last_ok_ms 不会在快照生成之后再变，块停更、或回放抽稀过的快照时，一次瞬时失败会被算成断了很久。
 * 隔一阵才取一次的来源，失败那一刻距上次成功本来就已经有一轮那么久，所以时限要加上错过的轮数：
 * 否则失败一次就标上、下一次成功又消失。
 */
function isDown(health: DataHealth, everyMs: number, generatedMs: number, limits: DownLimits): boolean {
  if (health.ok || health.last_ok_ms === null) return false;
  return generatedMs - health.last_ok_ms > limits.sourceDownMs + everyMs * limits.sourceMissedRounds;
}

/** 这张卡用到的数据源里断开的那些：每一侧按自己那一块的生成时刻判断。 */
export function downSourcesFor(
  card: CardId,
  health: HealthBySide,
  generatedMs: GeneratedBySide,
  limits: DownLimits,
): readonly DownSource[] {
  const byLabel = new Map<string, readonly DataHealth[]>();
  for (const side of SIDES) {
    const atMs = generatedMs[side];
    if (atMs === null) continue;
    for (const row of health[side]) {
      const info = sourceInfo(side, row.source);
      if (info === null || !info.cards.includes(card) || !isDown(row, info.everyMs ?? 0, atMs, limits)) continue;
      byLabel.set(info.label, [...(byLabel.get(info.label) ?? []), row]);
    }
  }
  return [...byLabel].map(([label, sources]) => ({ label, sources }));
}

/** 最多点几家的名字；再多就只说几家，明细在悬停提示里。 */
const NAMED_MAX = 2;

export function sourceTagText(down: readonly DownSource[]): string {
  const names = down.length > NAMED_MAX ? `${down.length} 家` : down.map((row) => row.label).join("、");
  return `数据源异常：${names}`;
}
