import type { Disclosure, FactorReason, FactorRow, ScoreBand, ScoreBlock, ScorePoint, ScoreView } from "../../contract/index.ts";
import { DASH, fmtDate, fmtInt, fmtPct, fmtRatio, toneOf } from "../../lib/format.ts";
import type { Tone } from "../../lib/format.ts";
import { ACCUMULATING, fmtBtc, fmtSigned } from "../../lib/formatMarket.ts";
import { evidenceStatus } from "./evidenceModel.ts";
import type { ChartBox } from "../terminal/chart.ts";
import { VOL_TAG_TEXT } from "../terminal/range/rangeModel.ts";
import { PHASE_LABEL } from "../terminal/wave/waveModel.ts";

/** 评分卡与抽屉的取数：全部是纯函数，只整理块里已有的字段，不重算分数。 */

export const NO_SCORE = "数据不足";

/** 分档名，与规则文件里的 label 一致；线上与影子版本以块里的 band_label 为准，这里只给小时预览用。 */
export const BAND_TEXT: Readonly<Record<ScoreBand, string>> = {
  strong_bear: "强空",
  bear: "偏空",
  neutral: "中性",
  bull: "偏多",
  strong_bull: "强多",
};

const BAND_TONE: Readonly<Record<ScoreBand, Tone>> = {
  strong_bear: "down",
  bear: "down",
  neutral: "flat",
  bull: "up",
  strong_bull: "up",
};

export function bandTone(band: ScoreBand | null): Tone {
  return band === null ? "na" : BAND_TONE[band];
}

export function scoreText(score: number | null): string {
  return score === null ? NO_SCORE : fmtSigned(score, 0);
}

/** 0–1 的占比 → "96%"。 */
export function shareText(share: number): string {
  return fmtPct(share * 100, { digits: 0, signed: false });
}

/** 评分版本、配置指纹与它绑定的因子集；旧快照没带因子集就不写，不拿因子表用的那一套冒充。 */
export function versionText(view: ScoreView): string {
  const set = view.factor_set_version;
  return [view.scorer_version, view.config_hash, ...(set === null ? [] : [`因子集 ${set}`])].join(" · ");
}

/** 因子表用的因子集；线上版本绑定的是另一套时一并写出，说明表里为什么有它没用到的因子。 */
export function tableSetText(block: ScoreBlock): string {
  const bound = block.live.factor_set_version;
  const table = block.factor_set_version;
  return bound === null || bound === table ? table : `${table}（线上版本用的是 ${bound}，多出的因子只观察）`;
}

export function spanText(fromMs: number, toMs: number): string {
  return `${fmtDate(fromMs, "UTC")} 至 ${fmtDate(toMs, "UTC")}`;
}

/**
 * 版本与状态（规格 12.3）：「实验评分 · 先验等权 · 长历史检验不显著」，或写出训练区间与留出集结果。
 * 定过权的版本不在这里写检验结论：那是样本内的数字，单拎出来像是证明，只在抽屉里连同说明一起给。
 * 影子版本的留出集数字不随块下发，`disclosure` 传 null，这一段就不写。
 */
export function statusText(view: ScoreView, disclosure: Disclosure | null): string {
  const head = view.status === "calibrated" ? "回测定权" : "实验评分";
  if (view.trained === null) return `${head} · 先验等权 · ${evidenceStatus(view.evidence)}`;
  const parts = [head, `训练区间 ${spanText(view.trained.from_ms, view.trained.to_ms)}`];
  if (disclosure !== null) {
    const { ic } = disclosure;
    parts.push(ic === null ? "留出集未核对" : `留出集 IC ${fmtSigned(ic.value, 3)}（N_eff ${fmtInt(ic.n_eff)}）`);
  }
  return parts.join(" · ");
}

// ---------------------------------------------------------------- 因子表
export const FAMILY_TEXT: Readonly<Record<FactorRow["family"], string>> = {
  F: "资金流",
  P: "持仓与杠杆",
  O: "期权",
  V: "波动与量能",
  S: "结构",
  E: "外部",
};

export const LAYER_TEXT: Readonly<Record<FactorRow["layer"], string>> = {
  core: "核心",
  satellite: "卫星",
  watch: "观察",
};

export const REASON_TEXT: Readonly<Record<FactorReason, string>> = {
  no_data: "无数据",
  low_coverage: "覆盖不足",
  stale_input: "输入过期",
  short_baseline: ACCUMULATING,
  zero_dispersion: "离散度为 0",
  disabled: "未启用",
  not_connected: "暂无读数（未接入，或刚换规则版本）",
};

/** 只看个别交易所的因子：名称里看不出来，与全所合计对不上时会被当成算错。 */
const SCOPE_TEXT: Readonly<Record<string, string>> = {
  P_oi_chg_4h: "持仓只算 Bybit",
  P_oi_chg_24h: "持仓只算 Bybit",
  P_oi_px_quadrant: "持仓只算 Bybit",
  P_oi_to_vol: "Bybit 持仓 ÷ 币安成交额",
};

/** 因子用的是哪家的数据；不需要特别说明的返回 null。 */
export function scopeText(factorId: string): string | null {
  return SCOPE_TEXT[factorId] ?? null;
}

const CATEGORY_TEXT: Readonly<Record<string, Readonly<Record<string, string>>>> = {
  P_oi_px_quadrant: {
    open_long: "多头开仓",
    close_long: "多头平仓",
    open_short: "空头开仓",
    close_short: "空头平仓",
    unknown: "价格与主动买卖不同向，不判断",
  },
  S_va_pos: { above: "价值区上方", inside: "价值区内", below: "价值区下方" },
  S_wave_phase: { none: "无阶段", ...PHASE_LABEL },
  E_event_window: { none: "窗口外", pre_24h: "事件前 24 小时", post_4h: "事件后 4 小时" },
};

const BREAKOUT_DIR: Readonly<Record<string, string>> = { up: "向上破位", down: "向下破位" };
const BREAKOUT_VOLUME: Readonly<Record<string, string>> = { ...VOL_TAG_TEXT, na: "量能未知" };

/** `方向.量能档.窗口.结局` → 中文；不是这个格式返回 null。 */
function breakoutText(cat: string): string | null {
  if (cat === "none") return "无破位";
  const [dir = "", volume = "", window, outcome] = cat.split(".");
  const [dirText, volumeText] = [BREAKOUT_DIR[dir], BREAKOUT_VOLUME[volume]];
  if (dirText === undefined || volumeText === undefined) return null;
  const extra = [window === "golden" ? "黄金窗口内" : null, outcome === "failed" ? "已失败" : null];
  return [dirText, volumeText, ...extra.filter((part) => part !== null)].join(" · ");
}

/** 类别取值的中文名；规则文件新增了这里还不认识的类别时原样显示。 */
export function categoryText(factorId: string, cat: string): string {
  const known = factorId === "S_breakout_state" ? breakoutText(cat) : CATEGORY_TEXT[factorId]?.[cat];
  return known ?? cat;
}

/** 小于 1 的百分数（费率、溢价）多给一位小数，否则全是 0.0x。 */
function fineDigits(value: number): number {
  return Math.abs(value) < 1 ? 3 : 2;
}

function plain(value: number, digits: number): string {
  return fmtSigned(value, digits).replace(/^\+/, "");
}

const RAW_FORMAT: Readonly<Record<string, (value: number) => string>> = {
  z: (value) => plain(value, 2),
  btc: (value) => `${fmtBtc(value)} BTC`,
  share: (value) => fmtPct(value * 100, { digits: 1, signed: false }),
  pct: (value) => fmtPct(value, { digits: fineDigits(value), signed: false }),
  pp: (value) => `${plain(value, fineDigits(value))} 百分点`,
  ratio: (value) => plain(value, 2),
  x: (value) => `${plain(value, 2)}×`,
  pctile: (value) => fmtPct(value, { digits: 0, signed: false }),
  atr: (value) => `${plain(value, 2)} ATR`,
  points: (value) => `${plain(value, 2)} 点`,
  sign: (value) => plain(value, 2),
};

/** 原始读数带单位；类别因子是类别名；取不到是占位符（原因写在标准化值那一栏）。 */
export function rawText(row: FactorRow): string {
  if (row.cat !== null) return categoryText(row.id, row.cat);
  if (row.raw === null) return DASH;
  const format = RAW_FORMAT[row.raw_unit];
  return format === undefined ? `${plain(row.raw, 2)} ${row.raw_unit}` : format(row.raw);
}

/** 读数来自「当前的箱体」的因子：没有箱体时就没有新读数，服务端会把它归到输入过期或无数据。 */
const BOX_FACTORS: ReadonlySet<string> = new Set(["S_range_pos_4h", "S_box_age_rel"]);
const NO_BOX = "当前没有箱体，或没有新读数";

function reasonText(id: string, reason: FactorReason): string {
  const boxless = BOX_FACTORS.has(id) && (reason === "stale_input" || reason === "no_data");
  return boxless ? NO_BOX : REASON_TEXT[reason];
}

/** 标准化值；取不到时写原因，不写 0。 */
export function normText(row: FactorRow): string {
  if (row.reason !== null) return reasonText(row.id, row.reason);
  return row.norm === null ? "按类别" : plain(row.norm, 2);
}

function trimmed(points: number): string {
  return fmtSigned(points, Number.isInteger(points) ? 0 : 1);
}

/** 「得分 / 权重」；没参与计分时写明为什么。 */
export function pointsText(row: FactorRow): string {
  if (row.weight === 0) return "只观察";
  if (row.points !== null) return `${trimmed(row.points)} / ${row.weight}`;
  return row.reason === null ? "许可未确认，不计" : "缺数据，不计";
}

/** 标准化用的基线样本数，带上其中长历史回灌的占比。 */
export function baselineText(row: FactorRow): string {
  if (row.baseline_n > 0) {
    const seeded = row.seed_share > 0 ? `（回灌 ${shareText(row.seed_share)}）` : "";
    return `${fmtInt(row.baseline_n)}${seeded}`;
  }
  if (row.reason === null) return "不需要";
  return row.reason === "short_baseline" ? "0" : DASH;
}

export function pointsTone(row: FactorRow): Tone {
  return toneOf(row.points);
}

export interface FactorGroups {
  readonly scored: readonly FactorRow[];
  readonly watch: readonly FactorRow[];
}

/** 计分的与只观察的分开，各自保持规则文件里的顺序。 */
export function splitFactors(rows: readonly FactorRow[]): FactorGroups {
  return { scored: rows.filter((row) => row.weight > 0), watch: rows.filter((row) => row.weight === 0) };
}

/** 训练 / 留出集数字的一句话；没有返回 null。 */
export function icText(ic: Disclosure["ic"]): string | null {
  if (ic === null) return null;
  return `${ic.window_h} 小时窗口 ${fmtSigned(ic.value, 3)}（t ${fmtRatio(ic.t_adj)}，N_eff ${fmtInt(ic.n_eff)}）`;
}

export function sampleText(sample: Disclosure["sample"]): string | null {
  if (sample === null) return null;
  return `${fmtInt(sample.span_days)} 天 · ${fmtInt(sample.n_bars)} 个正式格 · 有效样本 ${fmtInt(sample.n_eff)}`;
}

// ---------------------------------------------------------------- 曲线
/** 正式格的间隔（UTC 0 / 4 / 8 / 12 / 16 / 20 点）。 */
export const STEP_MS = 4 * 3_600_000;
const SCORE_MAX = 100;

export interface ChartPoint {
  readonly x: number;
  readonly y: number;
}

export interface HistoryChart {
  /** 每段连续正式格一条折线（SVG path 的 d）。 */
  readonly lines: readonly string[];
  /** 前后都缺格、连不成线的点。 */
  readonly dots: readonly ChartPoint[];
  readonly zeroY: number;
  readonly last: ChartPoint;
}

function round(value: number): number {
  return Math.round(value * 100) / 100;
}

/** 相邻两点隔了不止一个正式格就断开。 */
function segments(history: readonly ScorePoint[]): readonly (readonly ScorePoint[])[] {
  return history.reduce<readonly (readonly ScorePoint[])[]>((done, point) => {
    const current = done[done.length - 1];
    const previous = current?.[current.length - 1];
    if (current === undefined || previous === undefined || point.ts_ms - previous.ts_ms > STEP_MS) {
      return [...done, [point]];
    }
    return [...done.slice(0, -1), [...current, point]];
  }, []);
}

export interface TimeSpan {
  readonly fromMs: number;
  readonly toMs: number;
}

/** 几条曲线合起来的首末时刻（各自按时间升序）；一个点都没有返回 null。 */
export function spanOf(...lines: readonly (readonly ScorePoint[])[]): TimeSpan | null {
  const ends = lines.flatMap((line) => [line[0], line[line.length - 1]]).flatMap((point) => (point === undefined ? [] : [point.ts_ms]));
  return ends.length === 0 ? null : { fromMs: Math.min(...ends), toMs: Math.max(...ends) };
}

/**
 * 横轴按时间，纵轴固定 −100…100（不随数据缩放，免得小波动看着像大波动）；没有点返回 null。
 *
 * @param span 横轴的首末时刻；两条曲线画在同一张图上时传合起来的，默认是这条曲线自己的。
 */
export function historyChart(
  history: readonly ScorePoint[],
  box: ChartBox,
  span: TimeSpan | null = spanOf(history),
): HistoryChart | null {
  const latest = history[history.length - 1];
  if (latest === undefined || span === null) return null;
  const length = span.toMs - span.fromMs;
  const innerW = box.width - box.padX * 2;
  const innerH = box.height - box.padY * 2;
  const yOf = (score: number): number => round(box.padY + ((SCORE_MAX - score) / (2 * SCORE_MAX)) * innerH);
  const place = (point: ScorePoint): ChartPoint => ({
    x: round(box.padX + (length === 0 ? 1 : (point.ts_ms - span.fromMs) / length) * innerW),
    y: yOf(point.score),
  });
  const parts = segments(history).map((part) => part.map(place));
  return {
    lines: parts
      .filter((part) => part.length > 1)
      .map((part) => part.map(({ x, y }, index) => `${index === 0 ? "M" : "L"}${x},${y}`).join(" ")),
    dots: parts.filter((part) => part.length === 1).flat(),
    zeroY: yOf(0),
    last: place(latest),
  };
}
