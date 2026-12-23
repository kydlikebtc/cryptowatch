import type { LiqBand, LiqCalibration, LiqProfile, LiqProfileId, SweptBand } from "../../../contract/index.ts";
import { DASH, fmtRatio, fmtUsdM } from "../../../lib/format.ts";
import { distPct } from "../../../lib/formatMarket.ts";
import { venueName } from "../../terminal/venues.ts";

/** 清算估算带的取数与文案：全部是纯函数。**模型估算，不是真实持仓。** */

export const PROFILE_TEXT: Readonly<Record<LiqProfileId, string>> = { short: "短线带", major: "大级别带" };
export const STRENGTH_TEXT: Readonly<Record<LiqBand["strength"], string>> = { high: "强", med: "中" };

export interface CalibrationText {
  readonly label: string;
  readonly detail: string;
  /** 只有 true 时才允许显示金额。 */
  readonly calibrated: boolean;
}

export function calibrationText(calibration: LiqCalibration): CalibrationText {
  const { status, days, lift, spearman } = calibration;
  if (status === "calibrated") {
    const detail = `用 ${days ?? DASH} 天实际强平数据拟合；样本外命中提升 ${fmtRatio(lift)} 倍，相关系数 ${fmtRatio(spearman)}`;
    return { label: "模型估算 · 已校准", detail, calibrated: true };
  }
  if (status === "stale") {
    const detail = "上次校准之后规则变了或结果过旧，按未校准对待：只给相对强度，不给金额";
    return { label: "模型估算 · 校准已失效", detail, calibrated: false };
  }
  const progress = days === null ? "还没有实际强平数据" : `已积累 ${days} 天实际强平数据`;
  return {
    label: "模型估算 · 未校准",
    detail: `${progress}；校准达标之前只给相对强度，不给金额`,
    calibrated: false,
  };
}

export const NO_PRICE_TEXT = "没有现价，暂不出图";

/** 某一档没有出图的原因；空数组不等于「没有明显的带」。照常出图为 null。 */
export function profileGap(profile: LiqProfile, price: number | null): string | null {
  if (price === null) return NO_PRICE_TEXT;
  return profile.mmr.length === 0 ? `积累中：OI 历史还没覆盖这一档的 ${windowText(profile.window_h)}窗口` : null;
}

export interface SideBands {
  /** 空头的强平价位，在现价上方。 */
  readonly above: readonly LiqBand[];
  /** 多头的强平价位，在现价下方。 */
  readonly below: readonly LiqBand[];
}

export function bandsBySide(bands: readonly LiqBand[]): SideBands {
  return { above: bands.filter((b) => b.side === "short"), below: bands.filter((b) => b.side === "long") };
}

/** 距现价：按靠近现价的那一沿算（空头带取下沿，多头带取上沿）。 */
export function bandDistancePct(band: LiqBand, price: number | null): number | null {
  return distPct(band.side === "short" ? band.px_lo : band.px_hi, price);
}

/** 带的金额；没校准一律不给（页面不许自行折算）。 */
export function bandAmountText(band: LiqBand, calibrated: boolean): string | null {
  return calibrated && band.amount_m !== null ? `约 ${fmtUsdM(band.amount_m)}` : null;
}

export function sweptModelText(row: SweptBand, calibrated: boolean): string {
  if (!calibrated) return "未校准";
  return row.model_usd_m === null ? DASH : `约 ${fmtUsdM(row.model_usd_m)}`;
}

/** 实际强平额：含抽样流时只是下限；没有数据要和「没有强平」区分开。 */
export function sweptActualText(row: SweptBand): string {
  if (row.actual_usd_m === null) return "无强平数据";
  return `${row.actual_lower_bound ? "≥ " : ""}${fmtUsdM(row.actual_usd_m)}`;
}

/** 窗口长度：整天数写「N 天」，否则写小时。 */
export function windowText(hours: number): string {
  return hours % 24 === 0 ? `${hours / 24} 天` : `${hours} 小时`;
}

export function leverageText(leverage: LiqProfile["leverage"]): string {
  return leverage.map(({ lev, w }) => `${lev}× ${Math.round(w * 100)}%`).join("、");
}

export function mmrText(mmr: LiqProfile["mmr"]): string {
  return mmr.map((item) => `${venueName(item.venue)} ${(item.mmr * 100).toFixed(2)}%`).join("、");
}
