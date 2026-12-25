import type { CalibrationProgress, LiqBand, LiqCalibration, LiqProfile, LiqProfileId, SweptBand } from "../../../contract/index.ts";
import { DASH, fmtDateTime, fmtRatio, fmtTime, fmtUsdM } from "../../../lib/format.ts";
import { distPct, fmtLevel } from "../../../lib/formatMarket.ts";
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

const GAP_TEXT: Readonly<Record<CalibrationProgress["blocked_by"][number], string>> = {
  days: "天数不够",
  volatile_days: "大波动日不够",
  lift: "样本外命中提升没达标",
  spearman: "样本外相关系数没达标",
  params: "没有合格的参数",
  no_data: "拟合场所没有实际强平数据",
};

/** 天数保留一位、向下取：29.96 天不能写成「30 / 30」，看起来够了却没通过。 */
function daysText(days: number): string {
  return String(Math.floor(days * 10 + 1e-6) / 10);
}

/** 离校准还差多少：已积累的天数与大波动日，以及最近一次尝试没通过的原因。 */
function progressText(progress: CalibrationProgress): string {
  const { days, days_need, volatile_days, volatile_days_need, blocked_by } = progress;
  const sample = `已积累 ${daysText(days)} / ${days_need} 天实际强平数据，其中大波动日 ${volatile_days} / ${volatile_days_need} 天`;
  if (blocked_by.length === 0) return sample;
  return `${sample}；没通过：${blocked_by.map((gap) => GAP_TEXT[gap]).join("、")}`;
}

/** 横幅末尾的时刻：已达标过的写上次校准，其余写最近一次尝试；都没有为空串。 */
export function calibrationTimeText({ status, as_of_ms, progress }: LiqCalibration): string {
  const tried = progress?.last_try_ms ?? null;
  if (status === "uncalibrated" && tried !== null) return `（上次尝试 ${fmtDateTime(tried)}）`;
  return as_of_ms === null ? "" : `（上次校准 ${fmtDateTime(as_of_ms)}）`;
}

export function calibrationText(calibration: LiqCalibration): CalibrationText {
  const { status, days, lift, spearman, progress } = calibration;
  if (status === "calibrated") {
    const detail = `用 ${days ?? DASH} 天实际强平数据拟合；样本外命中提升 ${fmtRatio(lift)} 倍，相关系数 ${fmtRatio(spearman)}`;
    return { label: "模型估算 · 已校准", detail, calibrated: true };
  }
  if (status === "stale") {
    const why = "上次校准之后规则变了或结果过旧，按未校准对待：只给相对强度，不给金额";
    const detail = progress === null ? why : `${why}；${progressText(progress)}`;
    return { label: "模型估算 · 校准已失效", detail, calibrated: false };
  }
  const sofar = days === null ? "还没有实际强平数据" : `已积累 ${days} 天实际强平数据`;
  return {
    label: "模型估算 · 未校准",
    detail: `${progress === null ? sofar : progressText(progress)}；校准达标之前只给相对强度，不给金额`,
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

export interface SweptSpanText {
  readonly until: string;
  readonly range: string | null;
}

/**
 * 跨了几个 5 分钟才扫完的带：扫到几点、扫过哪段价位。表里的时间是开始扫的、价位是最重一档的，
 * 价格到那一档可能晚十来分钟，不写出来就像金额与价位对不上。一个桶扫完的、旧快照不知道的为 null。
 */
export function sweptSpanText(row: SweptBand): SweptSpanText | null {
  if (row.end_ms === null || row.end_ms <= row.ts_ms) return null;
  const range = row.px_lo === null || row.px_hi === null ? null : `${fmtLevel(row.px_lo)} – ${fmtLevel(row.px_hi)}`;
  return { until: `扫到 ${fmtTime(row.end_ms)}`, range };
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
