import type {
  CexPositionsBlock,
  HlPositionsBlock,
  LadderBlock,
  LiqEstBlock,
  LiqProfileId,
  PanoramaBlock,
  PanoramaView,
  RangeBlock,
} from "../../../contract/index.ts";
import type { BlockStatus } from "../../../data/blockStore.ts";
import { fmtDateTime, fmtUsdM } from "../../../lib/format.ts";
import { fmtLevel } from "../../../lib/formatMarket.ts";
import { NO_PRICE_TEXT } from "../../chain/liqest/liqEstModel.ts";
import type { AgeLevel } from "../../health/health.ts";
import { venueName } from "../../terminal/venues.ts";
import { PANORAMA_CONFIG } from "../config.ts";
import type { Basis } from "./describe.ts";

/** 图例旁的数据状态：每一路叠加数据现在能不能用、为什么不能用。纯函数。 */

/** 一路叠加数据（来自别的块）的现状。 */
export interface Overlay<T> {
  readonly payload: T | null;
  readonly status: BlockStatus;
  readonly level: AgeLevel | null;
}

export interface Overlays {
  readonly hl: Overlay<HlPositionsBlock>;
  readonly liqEst: Overlay<LiqEstBlock>;
  readonly cex: Overlay<CexPositionsBlock>;
  readonly ladder: Overlay<LadderBlock>;
  readonly chainLadder: Overlay<LadderBlock>;
  readonly range: Overlay<RangeBlock>;
}

export interface SourceNote {
  readonly id: keyof Overlays;
  readonly name: string;
  readonly basis: Basis | null;
  /** 正常为 null；否则是要显示给用户的原因。 */
  readonly issue: string | null;
}

function transportIssue(overlay: Overlay<unknown>): string | null {
  if (overlay.payload === null) {
    if (overlay.status === "no_data") return "暂无数据";
    return overlay.status === "error" ? "加载失败" : "加载中";
  }
  if (overlay.level === "stale") return "数据过期";
  return overlay.level === "delayed" ? "数据延迟" : null;
}

function hlIssue(block: HlPositionsBlock): string | null {
  if (block.liq_map !== null && block.cost_bands !== null) return null;
  const { pct } = block.coverage;
  const reason = pct === null ? "取不到全市场 OI" : `覆盖率不足（${pct.toFixed(1)}%）`;
  return `${reason}，清算地图与成本带暂缺`;
}

function liqEstIssue(block: LiqEstBlock): string | null {
  if (block.venues_used.length > 0 && block.price === null) return NO_PRICE_TEXT;
  return block.profiles.every((profile) => profile.bins.length === 0) ? "积累中" : null;
}

/** 图上清算估算泳道写什么：只看当前选的那一档。空泳道不等于「没有估算带」。照常出图为 null。 */
export function liqEstMissing(block: LiqEstBlock, id: LiqProfileId): string | null {
  const profile = block.profiles.find((row) => row.id === id);
  if (profile !== undefined && profile.bins.length > 0) return null;
  if (block.venues_used.length > 0 && block.price === null) return "没有现价";
  return profile === undefined || profile.mmr.length === 0 ? "积累中" : "暂无估算带";
}

const VENUE_ISSUE = { ok: null, warming: "积累中", disabled: "已停用" } as const;

/** 按场所写：持仓带上每所一列，哪一列空着、为什么空着都要点名。三所原因相同时只写原因。 */
function cexIssue(block: CexPositionsBlock): string | null {
  const isStale = (venue: string): boolean => block.unavailable.some((item) => item.id === `venue_stale:${venue}`);
  const reasons = block.batches.map(({ venue, state }) => ({
    venue,
    reason: VENUE_ISSUE[state] ?? (isStale(venue) ? "数据断更" : null),
  }));
  const [first] = reasons;
  if (first !== undefined && reasons.every(({ reason }) => reason === first.reason)) return first.reason;
  const named = reasons.filter(({ reason }) => reason !== null).map(({ venue, reason }) => `${venueName(venue)} ${reason}`);
  return named.join("、");
}

function note<T>(
  meta: Pick<SourceNote, "id" | "name" | "basis">,
  overlay: Overlay<T>,
  contentIssue: (payload: T) => string | null = () => null,
): SourceNote {
  const issue = transportIssue(overlay) ?? (overlay.payload === null ? null : contentIssue(overlay.payload));
  return { ...meta, issue };
}

export function sourceNotes(overlays: Overlays): readonly SourceNote[] {
  return [
    note({ id: "hl", name: "HL 持仓层", basis: "measured" }, overlays.hl, hlIssue),
    note({ id: "liqEst", name: "清算估算带", basis: "inferred" }, overlays.liqEst, liqEstIssue),
    note({ id: "cex", name: "CEX 估算批次", basis: "inferred" }, overlays.cex, cexIssue),
    note({ id: "ladder", name: "结构条目", basis: null }, overlays.ladder),
    note({ id: "chainLadder", name: "链上条目", basis: null }, overlays.chainLadder),
    note({ id: "range", name: "动态箱体", basis: "measured" }, overlays.range),
  ];
}

const CALIBRATION_TEXT = { calibrated: "已校准", uncalibrated: "未校准", stale: "校准已过期，按未校准处理" } as const;

export function calibrationText(block: LiqEstBlock | null): string {
  return block === null ? "未校准" : CALIBRATION_TEXT[block.calibration.status];
}

/** 图例里清算估算带的口径：没校准只有相对强度，校准之后才有估算金额。 */
export function liqEstText(block: LiqEstBlock | null): string {
  const what = block?.calibration.status === "calibrated" ? "相对强度与估算金额" : "只有相对强度";
  return `${what}，${calibrationText(block)}`;
}

const OI_INCOMPLETE = "这段时间没有凑齐三所 OI 数据（回补中或采集中断）";

/** 列宽小于 OI 数据的间隔：这个视图本来就没有 OI，不是缺数据。 */
function tooFine(view: Pick<PanoramaView, "col_ms">): boolean {
  return view.col_ms < PANORAMA_CONFIG.oiStepMs;
}

/** OI 泳道一个点都没有的原因。 */
export function oiGap(view: Pick<PanoramaView, "col_ms">): string {
  return tooFine(view) ? "这个视图没有 OI：列宽小于数据的 5 分钟间隔" : OI_INCOMPLETE;
}

/** 主动净量来自哪些序列；停更的不在里面，缺了哪一类要写出来。 */
export function netSourceText(venuesUsed: readonly string[]): string {
  if (venuesUsed.length === 0) return "没有可用的来源";
  const kinds = [["perp", "永续"], ["spot", "现货"]] as const;
  const missing = kinds.filter(([kind]) => !venuesUsed.some((key) => key.endsWith(`.${kind}`))).map(([, name]) => name);
  return `来自 ${venuesUsed.join("、")}${missing.length === 0 ? "" : `，缺${missing.join("、")}`}`;
}

/** 当前热图层在这个视图没有数据的原因（画在图上）；有数据为 null。 */
export function heatGap(view: PanoramaView, kind: "net" | "quad" | "hl" | "big" | null): string | null {
  if (kind === null || view[kind] !== null) return null;
  if (kind === "quad") {
    return tooFine(view) ? "这个视图没有四象限足迹：列宽小于持仓量数据的 5 分钟间隔" : `没有四象限足迹：${OI_INCOMPLETE}`;
  }
  if (kind === "big") return "大额主动成交从采集上线后开始积累，这个视图还没有数据";
  if (kind === "hl") return "这个视图还没有 HL 大户足迹数据";
  return "这个视图没有主动净量数据";
}

/** 卡片底部的口径小字。门槛与规则版本都取自数据。 */
export function cardNote(block: PanoramaBlock): string {
  const views = block.views;
  const hl = views.find((view) => view.hl !== null)?.hl ?? null;
  const big = views.find((view) => view.big !== null)?.big ?? null;
  const net = views.find((view) => view.net !== null)?.net ?? null;
  const hasLive = views.some((view) => view.live_candle !== null);
  const refPx = views.find((view) => view.hl_entry !== null)?.hl_entry?.ref_px ?? null;
  const parts = [
    hasLive
      ? `K 线来自 ${block.primary_venue}；最右侧虚线的一根还没收盘，收盘与高低点随实时价更新，其余各层只含已走完的列。`
      : `K 线来自 ${block.primary_venue}，只含已走完的列。`,
    `主动净量由 ${net === null ? "公开成交" : net.venues_used.join("、")} 的主动买卖推断，在每分钟的高低价之间等额摊分；四象限足迹由三所持仓量变化，配合币安的价格涨跌与主动买卖推断。强平额只含币安与 Bybit，不含 OKX。`,
    hl === null
      ? "HL 大户足迹为被追踪地址的实测成交。"
      : `HL 大户足迹为被追踪地址的实测成交，只计仓位名义额不小于 ${fmtUsdM(hl.min_pos_usd / 1e6)} 的地址。`,
  ];
  if (refPx !== null) {
    parts.push(
      `HL 加仓均价按加仓量加权，只算当前视图时间窗内的加仓，不扣之后的减仓，断线与停机期间的加仓没有计入；被套金额是加仓价处在亏损一侧的那部分，按 HL 标记价 ${fmtLevel(refPx)} 折算。`,
    );
  }
  if (big !== null) {
    const tiers = big.tiers_usd.map((usd) => fmtUsdM(usd / 1e6)).join(" / ");
    parts.push(
      `大额主动成交按母单分三档（${tiers} 起），自 ${fmtDateTime(big.since_ms)} 开始采集；识别不出拆单，做市对冲单也会计入。`,
    );
  }
  parts.push("图上的斜线底纹表示那段时间没有数据或收得不全，不是没有发生。");
  parts.push(`清算估算带与 CEX 批次由公开聚合数据推算，不是真实持仓。自定基线，规则版本 ${block.rule_version}。`);
  return parts.join("");
}
