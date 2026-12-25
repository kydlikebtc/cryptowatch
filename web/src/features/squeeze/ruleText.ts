import type { FactorKey, FactorRules, HitCode, ScoreTier, SqueezeRules } from "../../contract/index.ts";
import { fmtUsdM } from "../../lib/format.ts";

/** 把服务端下发的规则翻译成可读的中文条目。全部由数据生成，不写死任何阈值。 */

export interface FactorText {
  readonly key: FactorKey;
  readonly label: string;
  /** 该因子理论上能拿到的最高分。 */
  readonly maxScore: number;
  /** 适用范围等补充说明。 */
  readonly note: string | null;
  readonly lines: readonly string[];
}

const MINUS = "−";

/** 阈值数字：负号用真正的减号，不补多余的 0。 */
function n(value: number): string {
  return String(value).replace("-", MINUS);
}

function tierLines(prefix: string, tiers: readonly ScoreTier[], suffix = ""): readonly string[] {
  return tiers.map((tier) => `${prefix}${n(tier.threshold)}${suffix} +${tier.score}`);
}

function maxOf(scores: readonly number[]): number {
  return scores.reduce((max, score) => Math.max(max, score), 0);
}

function topTier(tiers: readonly ScoreTier[]): number {
  return maxOf(tiers.map((tier) => tier.score));
}

function f1(rule: FactorRules["f1"]): FactorText {
  return {
    key: "f1",
    label: rule.label,
    maxScore: rule.no_spot_score + maxOf(rule.interval_scores.map((s) => s.score)),
    note: "结算周期加分可与「本所无现货」叠加；没列出的结算周期不加分",
    lines: [
      `本所无现货 +${rule.no_spot_score}`,
      ...rule.interval_scores.map((s) => `费率 ${s.interval_h}h 一结 +${s.score}`),
    ],
  };
}

function f2(rule: FactorRules["f2"]): FactorText {
  return {
    key: "f2",
    label: rule.label,
    maxScore: topTier(rule.ratio_lt),
    note: `仅 OI ≤ ${fmtUsdM(rule.max_oi_m)} 的标的计分`,
    lines: tierLines("OI ÷ 24h 成交额 < ", rule.ratio_lt),
  };
}

function f3(rule: FactorRules["f3"]): FactorText {
  return {
    key: "f3",
    label: rule.label,
    maxScore: topTier(rule.doi_gte),
    note: "24h 与 48h 的 OI 变化取较大者；按美元价值算，含价格涨跌",
    lines: tierLines("≥ ", rule.doi_gte, "%"),
  };
}

function f4(rule: FactorRules["f4"]): FactorText {
  return {
    key: "f4",
    label: rule.label,
    maxScore: topTier(rule.funding_lte) + rule.basis_bonus,
    note: "费率为单期费率",
    lines: [
      ...tierLines("费率 ≤ ", rule.funding_lte, "%"),
      `基差 ≤ ${n(rule.basis_lte_pct)}% 再 +${rule.basis_bonus}`,
    ],
  };
}

function f5(rule: FactorRules["f5"]): FactorText {
  return {
    key: "f5",
    label: rule.label,
    maxScore: topTier(rule.ls_div_gte) + rule.glb_ls_bonus,
    note: "大户多空比 ÷ 全体多空比",
    lines: [
      ...tierLines("大户 ÷ 全体 ≥ ", rule.ls_div_gte),
      `全体多空比 < ${n(rule.glb_ls_lt)} 再 +${rule.glb_ls_bonus}`,
    ],
  };
}

function f6(rule: FactorRules["f6"]): FactorText {
  return {
    key: "f6",
    label: rule.label,
    maxScore: topTier(rule.max_3d_gte) + rule.dd_bonus,
    note: "看近 30 日有没有暴涨过，以及近 7 日是否回撤到位",
    lines: [
      ...tierLines("30 日最大 3 日涨幅 ≥ ", rule.max_3d_gte, "%"),
      `7 日回撤在 ${n(rule.dd_7d_min_pct)}% ~ ${n(rule.dd_7d_max_pct)}% 之间 再 +${rule.dd_bonus}`,
    ],
  };
}

export function describeFactors(factors: FactorRules): readonly FactorText[] {
  return [f1(factors.f1), f2(factors.f2), f3(factors.f3), f4(factors.f4), f5(factors.f5), f6(factors.f6)];
}

const USD_PER_M = 1_000_000;

export function describePrefilter(rule: SqueezeRules["prefilter"]): readonly string[] {
  return [
    `24h 成交额 ≥ ${fmtUsdM(rule.min_vol_24h_usd / USD_PER_M)}`,
    `且满足任一：24h 涨跌幅绝对值 ≥ ${n(rule.abs_chg_24h_gte_pct)}%`,
    `资金费率 ≤ ${n(rule.funding_lte_pct)}%`,
    ...(rule.include_no_spot ? ["本所无现货"] : []),
    `成交额排名前 ${rule.top_vol_rank}`,
    `每所深扫上限 ${rule.deep_scan_limit} 个`,
  ];
}

export interface HitText {
  readonly code: HitCode;
  readonly text: string;
}
export interface HitGroup {
  /** 所属因子的名称。 */
  readonly label: string;
  readonly hits: readonly HitText[];
}

/** 最宽的一档：命中任何一档都算命中这一项。分档按从严到宽排列。 */
function loosest(tiers: readonly ScoreTier[]): string {
  return n(tiers.at(-1)?.threshold ?? 0);
}

/** 全部命中条件，按因子分组；门槛取自规则。 */
export function describeHits(factors: FactorRules): readonly HitGroup[] {
  const { f1: structure, f2: turnover, f3: oi, f4: funding, f5: chips, f6: gene } = factors;
  const intervals = structure.interval_scores.map((s) => `${s.interval_h}h`).join(" / ");
  const drawdown = `${n(gene.dd_7d_min_pct)}% ~ ${n(gene.dd_7d_max_pct)}%`;
  const group = (label: string, ...hits: readonly (readonly [HitCode, string])[]): HitGroup => ({
    label,
    hits: hits.map(([code, text]) => ({ code, text })),
  });
  return [
    group(structure.label, ["f1.no_spot", "本所无现货"], ["f1.interval", `费率 ${intervals} 一结`]),
    group(turnover.label, ["f2.ratio", `OI ÷ 成交额 < ${loosest(turnover.ratio_lt)}`]),
    group(oi.label, ["f3.doi", `OI 增幅 ≥ ${loosest(oi.doi_gte)}%`]),
    group(
      funding.label,
      ["f4.funding", `费率 ≤ ${loosest(funding.funding_lte)}%`],
      ["f4.basis", `基差 ≤ ${n(funding.basis_lte_pct)}%`],
    ),
    group(
      chips.label,
      ["f5.ls_div", `大户 ÷ 全体 ≥ ${loosest(chips.ls_div_gte)}`],
      ["f5.glb_ls", `全体多空比 < ${n(chips.glb_ls_lt)}`],
    ),
    group(
      gene.label,
      ["f6.max_3d", `3 日涨幅 ≥ ${loosest(gene.max_3d_gte)}%`],
      ["f6.dd_7d", `7 日回撤 ${drawdown}`],
    ),
  ];
}

/** 两所怎么配对；旧规则没有价差门槛，只按代号配对。 */
export function describePairing(rule: SqueezeRules["dual"]): string {
  if (rule.max_price_diff_pct === null) return "两所代号相同就配对，不比较价格";
  return `两所代号相同、按合约倍数换算后价差不超过 ${n(rule.max_price_diff_pct)}% 才配对`;
}

/** 什么时候记一条信号：现行规则只在进入阶段时记，旧规则停留时过了冷却期会再记。 */
function recordingLines(rule: SqueezeRules["signals"]): readonly string[] {
  const cooldown = n(rule.cooldown_h);
  if (rule.repeat_in_stage) return [`同一标的同一阶段 ${cooldown} 小时内不重复记录，停留更久会再记一条`];
  return [
    "只在标的进入非观察阶段时记一条，停留期间不重复记",
    ...(rule.stage_gap_min > 0 ? [`中断不超过 ${rule.stage_gap_min} 分钟仍算连续停留，不算重新进入`] : []),
    ...(rule.cooldown_h > 0
      ? [`距同一标的同一阶段的上一条不满 ${cooldown} 小时，再次进入也不记（压住来回抖动）`]
      : []),
  ];
}

function statsLine(rule: SqueezeRules["signals"]): string {
  const rows = `最多展示最近 ${rule.max_rows} 条信号`;
  if (rule.perf_periods_d.length === 0) return `阶段统计取近 ${rule.stats_days} 日；${rows}`;
  const periods = rule.perf_periods_d.map((days) => `近 ${days} 日`).join(" / ");
  return `阶段表现统计${periods}，只算当前规则版本；${rows}`;
}

export function describeSignals(rule: SqueezeRules["signals"]): readonly string[] {
  return [
    ...recordingLines(rule),
    `归因窗口：${rule.windows_h.map((h) => `+${h}h`).join(" / ")}`,
    `窗口结束 ${rule.settle_delay_min} 分钟后才回填，只用已收盘的 15 分钟 K 线`,
    `K 线覆盖率低于 ${n(rule.min_kline_coverage_pct)}% 不回填`,
    statsLine(rule),
  ];
}
