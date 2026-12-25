import type {
  CostBand,
  CoverageState,
  DataHealth,
  HlCoverage,
  HlGroup,
  HlTag,
  LiqMapBin,
  PositionSide,
  QuadrantId,
  SmartEvent,
  TagGroup,
} from "../../../contract/index.ts";
import { DASH, fmtPct } from "../../../lib/format.ts";
import { fmtLevel } from "../../../lib/formatMarket.ts";

/** HL 卡组的取数与文案：全部是纯函数。这一层都是逐户实测。 */

export interface CoverageText {
  readonly label: string;
  readonly hint: string;
  /** 对应 .ptag 的样式；普通状态不加颜色。 */
  readonly tag: "live" | "delayed" | "snap";
}

export const COVERAGE_TEXT: Readonly<Record<CoverageState, CoverageText>> = {
  census: { label: "地址普查中", hint: "被追踪的仓位还太少，各张地图先不出图", tag: "snap" },
  warming: { label: "覆盖积累中", hint: "已经出图，但覆盖率还不够高，清算磁力先不下结论", tag: "snap" },
  ok: { label: "覆盖达标", hint: "地图与清算磁力都可用", tag: "live" },
  degraded: { label: "部分仓位过期", hint: "超过时限没刷新的仓位偏多，读数可能偏小", tag: "delayed" },
};

export const QUADRANT_TEXT: Readonly<Record<QuadrantId, string>> = {
  long_profit: "多头浮盈",
  long_underwater: "多头浮亏",
  short_profit: "空头浮盈",
  short_underwater: "空头浮亏",
};

export const TAG_TEXT: Readonly<Record<HlTag, string>> = {
  smart: "常盈利",
  weak: "常亏损",
  mm: "做市类",
  neutral: "普通",
};
export const GROUP_TEXT: Readonly<Record<HlGroup, string>> = { ...TAG_TEXT, whale: "鲸" };

/** 群体某一侧的明细；旧快照没有的键是 null，不能当成 0。 */
export interface GroupSide {
  readonly usdM: number;
  readonly n: number | null;
  readonly avgPx: number | null;
  readonly upnlUsdM: number | null;
  readonly winPct: number | null;
}

export function groupSide(group: TagGroup, side: PositionSide): GroupSide {
  return side === "long"
    ? {
        usdM: group.long_usd_m,
        n: group.long_n,
        avgPx: group.long_avg_px,
        upnlUsdM: group.long_upnl_usd_m,
        winPct: group.long_win_pct,
      }
    : {
        usdM: group.short_usd_m,
        n: group.short_n,
        avgPx: group.short_avg_px,
        upnlUsdM: group.short_upnl_usd_m,
        winPct: group.short_win_pct,
      };
}

/** 浮盈的户数占比（按户数，不按金额）。 */
export function winText(winPct: number | null): string {
  return winPct === null ? `浮盈户 ${DASH}` : `${fmtPct(winPct, { digits: 0, signed: false })} 户浮盈`;
}

/** 强平方式（交易所成交明细里的原文）；不认识的原样显示。 */
const LIQ_METHOD_TEXT: Readonly<Record<string, string>> = { market: "市价强平", backstop: "清算库接管" };

export function liqMethodText(method: string | null): string {
  if (method === null) return DASH;
  return LIQ_METHOD_TEXT[method] ?? method;
}

/** 覆盖率进度条的长度：0–100。接口口径有时差，原值可能略超过 100，文字照实显示。 */
export function coverageBarPct(pct: number | null): number {
  return pct === null ? 0 : Math.min(100, Math.max(0, pct));
}

/** 地图 / 四象限 / 成本带为 null 的原因。 */
export function mapMissingReason(coverage: HlCoverage): string {
  if (coverage.pct === null) return "取不到全市场 OI，覆盖率算不出来，这张图先不出";
  if (coverage.state === "census") return "地址普查中：被追踪的仓位还太少，覆盖率够了会自动出图";
  return "本轮没有算出这张图，等下一轮";
}

export interface MissingReason {
  /** KPI 格里的短句。 */
  readonly short: string;
  readonly detail: string;
}

/** 清算磁力为 null 的原因。它为 null 不等于「均衡」。 */
export function magnetMissingReason(coverage: HlCoverage): MissingReason {
  if (coverage.pct === null) return { short: "取不到 OI", detail: mapMissingReason(coverage) };
  if (coverage.state === "census") return { short: "地址普查中", detail: mapMissingReason(coverage) };
  if (coverage.state === "warming") {
    return { short: "覆盖率不足", detail: "覆盖率还不够高，磁力先不下结论（不是「均衡」）" };
  }
  const stale = coverage.state === "degraded" ? "；另有较多仓位过期未计入" : "";
  return {
    short: "待清算额不足",
    detail: `现价附近的待清算额太少，或覆盖率刚跌破要求，磁力先不下结论（不是「均衡」）${stale}`,
  };
}

export interface SourceSummary {
  readonly total: number;
  readonly okN: number;
  readonly failing: readonly string[];
}

export function sourceSummary(sources: readonly DataHealth[]): SourceSummary {
  const failing = sources.filter((s) => !s.ok).map((s) => `${s.source}（${s.error ?? "无错误信息"}）`);
  return { total: sources.length, okN: sources.length - failing.length, failing };
}

export function binUsdM(bin: LiqMapBin, side: PositionSide): number {
  return side === "long" ? bin.long_usd_m : bin.short_usd_m;
}

/** 某一侧名义额最大的几档，按金额降序。 */
export function topBins(bins: readonly LiqMapBin[], side: PositionSide, count: number): readonly LiqMapBin[] {
  return bins
    .filter((bin) => binUsdM(bin, side) > 0)
    .sort((a, b) => binUsdM(b, side) - binUsdM(a, side))
    .slice(0, count);
}

/** 离现价最近的几条成本带，保持原来的降序。没有现价时以「现价所在带」为中心。 */
export function nearestBands(bands: readonly CostBand[], price: number | null, count: number): readonly CostBand[] {
  if (bands.length <= count) return bands;
  const mid = (band: CostBand): number => (band.lo + band.hi) / 2;
  const atPrice = bands.find((band) => band.state_code === "at_price");
  const anchor = price ?? (atPrice ? mid(atPrice) : null);
  if (anchor === null) return bands.slice(0, count);
  const kept = new Set(
    [...bands].sort((a, b) => Math.abs(mid(a) - anchor) - Math.abs(mid(b) - anchor)).slice(0, count),
  );
  return bands.filter((band) => kept.has(band));
}

/** 状态码里带的占优方向；现价所在带与多空混合没有占优方向。 */
export function bandDominantSide(band: CostBand): PositionSide | null {
  if (band.state_code.startsWith("long_")) return "long";
  if (band.state_code.startsWith("short_")) return "short";
  return null;
}

/**
 * 已核对、但这一笔没有单独查过仓位：同一地址连着几笔时只查一次，结果记在最后一笔上。
 * 查过的仓位一定有均价，所以拿均价是否为空来认。
 */
export function wasSkipped(event: SmartEvent): boolean {
  return event.confirmed && event.pos_btc !== 0 && event.entry_px === null;
}

/** 动向事件的强平价：空值要说清是「还没确认」「没单独查」「接口不给」还是「已经没有仓位」。 */
export function eventLiqText(event: SmartEvent): string {
  if (event.liq_px !== null) return fmtLevel(event.liq_px);
  if (event.pos_btc === 0) return DASH;
  if (!event.confirmed) return "待确认";
  return wasSkipped(event) ? "未查" : "接口未给";
}
