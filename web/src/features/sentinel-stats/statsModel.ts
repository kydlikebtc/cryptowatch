import type {
  BaselineRow,
  SampleTag,
  SentinelEvent,
  SentinelStatsBlock,
  StatsPeriod,
  StatsRow,
  StatsSource,
  WindowStats,
} from "../../contract/index.ts";
import { DASH, fmtInt, fmtPct, toneOf } from "../../lib/format.ts";
import type { Tone } from "../../lib/format.ts";
import type { AgeLevel } from "../health/health.ts";

/**
 * 哨兵事后表现的展示逻辑：取哪一行、徽标怎么写、表里有哪几行。
 *
 * 展示纪律（与契约的 sample_tag 一致）：样本不足时只有样本数，统计一律是占位符，绝不写 0；
 * 占比必须和样本数、区间一起出现；线上与回放不合并；措辞只说「过去怎样」。
 */

/** 找统计要用到的事件字段：与服务端的聚合键一致，少对一项就会把别的事件的数字贴过来。 */
export type StatsKey = Pick<SentinelEvent, "rule_id" | "rule_version" | "dir" | "severity">;

/** 一条规则（在某个方向、某个严重度上）的全部统计；没有样本的格是 null。 */
export type RuleStats = Readonly<Record<StatsSource, Readonly<Record<StatsPeriod, StatsRow | null>>>>;

export const PERIOD_LABEL: Readonly<Record<StatsPeriod, string>> = { "30d": "近 30 日", all: "全部" };

const TAG_TEXT: Readonly<Record<SampleTag, string>> = {
  insufficient: "样本不足",
  low_confidence: "低置信",
  ok: "正常",
};
/** 样本分级的两道门槛，与契约包的 SAMPLE_MIN_N / SAMPLE_OK_N 一致；分级本身由服务端给出，这里只用于措辞。 */
export const SAMPLE_GATES = { minN: 30, okN: 100 } as const;
/** 徽标上展示的窗口（小时）；块里没有这个窗口时用最长的。 */
const BADGE_WINDOW_H = 24;

/** 取一个事件对应的统计；一行都没有时返回 null。 */
export function statsFor(block: SentinelStatsBlock, key: StatsKey): RuleStats | null {
  const mine = block.rows.filter(
    (row) =>
      row.rule_id === key.rule_id &&
      row.rule_version === key.rule_version &&
      row.dir === key.dir &&
      row.severity === key.severity,
  );
  if (mine.length === 0) return null;
  const pick = (source: StatsSource, period: StatsPeriod): StatsRow | null =>
    mine.find((row) => row.source === source && row.period === period) ?? null;
  return {
    live: { "30d": pick("live", "30d"), all: pick("live", "all") },
    replay: { "30d": pick("replay", "30d"), all: pick("replay", "all") },
  };
}

/** 打开抽屉时先看哪个周期：近 30 日有样本就看近 30 日。 */
export function defaultPeriod(stats: RuleStats): StatsPeriod {
  return stats.live["30d"] === null && stats.replay["30d"] === null ? "all" : "30d";
}

/** 占比：取整到 1%（样本量撑不起小数）。 */
export function fmtShare(value: number | null): string {
  return fmtPct(value, { digits: 0, signed: false });
}

/** 占比的 95% 区间："46–69"。 */
export function fmtInterval(low: number | null, high: number | null): string {
  return low === null || high === null ? DASH : `${low.toFixed(0)}–${high.toFixed(0)}`;
}

/** 块延迟 / 过期的说明；正常或还不能下结论时为 null。 */
export function ageText(level: AgeLevel | null): string | null {
  if (level === "stale") return "数据过期";
  return level === "delayed" ? "数据延迟" : null;
}

export interface BadgeView {
  readonly text: string;
  /** 样本分级，决定样式；近 30 日没有线上样本时为 null。 */
  readonly tag: SampleTag | null;
}

/** 以全角括号收尾，后面的标记可以直接接上。 */
function resultText(row: StatsRow, w: WindowStats): string {
  if (row.dir === 0) return `平均涨跌幅 ${fmtPct(w.avg_abs_ret_pct, { signed: false })}（不分方向）`;
  return `顺向 ${fmtShare(w.win_rate_pct)}（区间 ${fmtInterval(w.ci_low_pct, w.ci_high_pct)}）`;
}

/**
 * 徽标文案，只看线上近 30 日。
 * `n` 是触发次数；24 小时窗口里已回填的次数与它不同时把后者写出来——它才是百分比的分母。
 */
export function badgeView(stats: RuleStats): BadgeView {
  const row = stats.live["30d"];
  if (row === null) return { tag: null, text: `${PERIOD_LABEL["30d"]}没有线上样本` };
  const head = `${PERIOD_LABEL["30d"]} n=${row.n}`;
  const w = row.by_window.find((item) => item.window_h === BADGE_WINDOW_H) ?? row.by_window.at(-1);
  if (w === undefined) return { tag: "insufficient", text: `${head} · ${TAG_TEXT.insufficient}` };
  const window = `${w.window_h}h`;
  const partial = w.filled === row.n ? "" : `已回填 ${w.filled} · `;
  if (w.sample_tag === "insufficient") {
    // 触发够多却仍然不足，是因为多数还没到期：把已回填数写出来，否则「n=40 · 样本不足」自相矛盾。
    const why = row.n < SAMPLE_GATES.minN ? "" : `${window} ${partial}`;
    return { tag: w.sample_tag, text: `${head} · ${why}${TAG_TEXT.insufficient}` };
  }
  const mark = w.sample_tag === "ok" ? "" : `· ${TAG_TEXT[w.sample_tag]}`;
  return { tag: w.sample_tag, text: `${head} · ${window} ${partial}${resultText(row, w)}${mark}` };
}

export interface StatsCell {
  readonly text: string;
  /** 第二行小字（占比的区间）。 */
  readonly sub?: string;
  readonly tone: Tone;
}

export interface StatsLine {
  readonly label: string;
  /** 每个窗口一格，顺序同传入的 windows。 */
  readonly cells: readonly StatsCell[];
}

const NONE: StatsCell = { text: DASH, tone: "na" };

type Render<T> = (item: T) => StatsCell;

function signed(value: number | null): StatsCell {
  return value === null ? NONE : { text: fmtPct(value), tone: toneOf(value) };
}

function plain(text: string): StatsCell {
  return text === DASH ? NONE : { text, tone: "flat" };
}

function shareCell(w: WindowStats): StatsCell {
  if (w.win_rate_pct === null) return NONE;
  return { ...plain(fmtShare(w.win_rate_pct)), sub: fmtInterval(w.ci_low_pct, w.ci_high_pct) };
}

const absCell: Render<WindowStats> = (w) => plain(fmtPct(w.avg_abs_ret_pct, { signed: false }));

/** 有方向的事件：全部按顺着事件方向的口径。 */
const DIRECTIONAL: readonly (readonly [string, Render<WindowStats>])[] = [
  ["顺向占比", shareCell],
  ["平均顺向收益", (w) => signed(w.avg_ret_pct)],
  ["顺向收益中位数", (w) => signed(w.med_ret_pct)],
  ["相对同期基准", (w) => signed(w.edge_pct)],
  ["平均最大有利", (w) => signed(w.avg_mfe_pct)],
  ["平均最大不利", (w) => signed(w.avg_mae_pct)],
  ["平均涨跌幅", absCell],
];
/** 无方向的事件：只有幅度，没有对错。 */
const DIRECTIONLESS: readonly (readonly [string, Render<WindowStats>])[] = [
  ["平均涨跌幅", absCell],
  ["平均最大上行", (w) => signed(w.avg_mfe_pct)],
  ["平均最大下行", (w) => signed(w.avg_mae_pct)],
];

function lines<T extends { readonly window_h: number }>(
  specs: readonly (readonly [string, Render<T>])[],
  items: readonly T[],
  windows: readonly number[],
): readonly StatsLine[] {
  const byWindow = new Map(items.map((item) => [item.window_h, item]));
  return specs.map(([label, render]) => ({
    label,
    cells: windows.map((window) => {
      const item = byWindow.get(window);
      return item === undefined ? NONE : render(item);
    }),
  }));
}

/** 基准时点太少的窗口，减出来的差值同样不可信：只清掉差值，别的统计不受影响。块里没有对应基准行的照旧。 */
function dropThinEdge(row: StatsRow, baseline: readonly BaselineRow[]): readonly WindowStats[] {
  const same = baseline.filter((item) => item.source === row.source && item.period === row.period);
  const thin = new Set(same.filter((item) => item.n < SAMPLE_GATES.minN).map((item) => item.window_h));
  return row.by_window.map((w) => (thin.has(w.window_h) ? { ...w, edge_pct: null } : w));
}

/** 一栏里的完整表：样本数在最前、分级在最后，中间是统计。`baseline` 传整个块的基准，这里自己挑同期的。 */
export function statsTable(
  row: StatsRow,
  windows: readonly number[],
  baseline: readonly BaselineRow[],
): readonly StatsLine[] {
  const specs: readonly (readonly [string, Render<WindowStats>])[] = [
    ["已回填", (w) => plain(fmtInt(w.filled))],
    ["互不重叠", (w) => plain(fmtInt(w.n_eff))],
    ...(row.dir === 0 ? DIRECTIONLESS : DIRECTIONAL),
    ["扎堆占比", (w) => plain(fmtShare(w.cluster_share_pct))],
    ["样本分级", (w) => plain(TAG_TEXT[w.sample_tag])],
  ];
  return lines(specs, dropThinEdge(row, baseline), windows);
}

/** 基准同样要攒够个数才给数字，否则一两个时点就能写出「上涨占比 100%」。 */
function baselineCell(render: Render<BaselineRow>): Render<BaselineRow> {
  return (row) => (row.n < SAMPLE_GATES.minN ? NONE : render(row));
}

const BASELINE: readonly (readonly [string, Render<BaselineRow>])[] = [
  ["时点数", (b) => plain(fmtInt(b.n))],
  ["上涨占比", baselineCell((b) => plain(fmtShare(b.up_share_pct)))],
  ["平均收益", baselineCell((b) => signed(b.avg_ret_pct))],
  ["平均涨跌幅", baselineCell((b) => plain(fmtPct(b.avg_abs_ret_pct, { signed: false })))],
];

function baselineOf(block: SentinelStatsBlock, period: StatsPeriod, source: StatsSource): readonly BaselineRow[] {
  return block.baseline.filter((row) => row.period === period && row.source === source);
}

/** 这个周期有没有某个来源的基准；没有回放样本的周期、旧快照与链上侧都没有回放的。 */
export function hasBaseline(block: SentinelStatsBlock, period: StatsPeriod, source: StatsSource): boolean {
  return baselineOf(block, period, source).length > 0;
}

/**
 * 同期无条件基准：不看任何信号，同样的窗口平均下来怎样。
 * 线上与回放发生在两段不同的历史里，各有各的基准，绝不混在一张表里。
 */
export function baselineTable(block: SentinelStatsBlock, period: StatsPeriod, source: StatsSource): readonly StatsLine[] {
  return lines(BASELINE, baselineOf(block, period, source), block.windows_h);
}
