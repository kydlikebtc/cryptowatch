import type {
  BatchItem,
  BatchSide,
  BatchStatus,
  CexVenue,
  Dir3,
  RatioKind,
  TiltLabel,
  TiltRow,
  VenueBatches,
} from "../../../contract/index.ts";
import { DASH, fmtPct, fmtUsdM } from "../../../lib/format.ts";
import { ACCUMULATING, fmtBtc, fmtHours } from "../../../lib/formatMarket.ts";
import { CHAIN_CONFIG } from "../chainConfig.ts";

/** CEX 估算层的文案与取数：全部是纯函数。批次是估算，倾向是比例统计，都不是逐户实测。 */

const HOUR_MS = 3_600_000;

export const BATCH_SIDE_TEXT: Readonly<Record<BatchSide, string>> = {
  long: "多头",
  short: "空头",
  unknown: "方向不明",
};

export const CONFIDENCE_TEXT: Readonly<Record<BatchItem["confidence"], string>> = { high: "高", mid: "中", low: "低" };

/** 批次状态的色调，沿用资金费率状态标签（.ftone）的四种：说的是这批仓位自己的盈亏处境，不是行情方向。 */
export const STATUS_TONE: Readonly<Record<BatchStatus, "bullish" | "bearish" | "caution" | "neutral">> = {
  cleared: "neutral",
  expired: "neutral",
  unlabeled: "neutral",
  stopping_out: "bearish",
  underwater_holding: "caution",
  underwater_reducing: "caution",
  taking_profit: "bullish",
  in_profit_holding: "bullish",
  in_profit_reduced: "bullish",
  back_to_cost: "caution",
  fresh: "neutral",
  contested: "neutral",
};

const CLEARED_TEXT: Readonly<Record<NonNullable<BatchItem["cleared_reason"]>, string>> = {
  stop: "止损离场",
  profit: "止盈离场",
  flat: "平出",
};

/** 规模是小时内对冲之后的净增量，只能说「不少于」。 */
export function batchSizeText(item: BatchItem): { readonly btc: string; readonly usd: string } {
  return { btc: `不少于 ${fmtBtc(item.size_btc)} BTC`, usd: `≥ ${fmtUsdM(item.size_usd_m)}` };
}

/** 状态旁边的补充：已出清的写原因，其余写进入该状态多久。 */
export function statusDetail(item: BatchItem, nowMs: number): string {
  if (item.cleared_reason !== null) return CLEARED_TEXT[item.cleared_reason];
  return `持续 ${fmtHours((nowMs - item.status_since_ms) / HOUR_MS)}`;
}

export function retainedText(item: BatchItem): { readonly value: string; readonly method: string | null } {
  return {
    value: fmtPct(item.retained_pct, { digits: 1, signed: false }),
    method: item.retained_method === "net_oi" ? "按 OI 净变化" : null,
  };
}

/** 一所没有可列的批次时的说明；有批次返回 null。 */
export function venueEmptyText(venue: VenueBatches, disabledReason: string | null): string | null {
  if (venue.state === "disabled") return disabledReason ?? "该场所已停用";
  if (venue.state === "warming") {
    return `${ACCUMULATING}：已有 ${venue.valid_hours} 个有效小时，历史够了才开始识别批次`;
  }
  return venue.items.length === 0 ? "近期没有显著批次" : null;
}

const KIND_METRIC: Readonly<Record<RatioKind, string>> = {
  top_position: "持仓量",
  top_account: "账户数",
  all_account: "账户数",
};

/** 口径名：OKX 官方叫「精英」，与币安的「大户」定义不同，不能混着叫。 */
export function kindText(venue: CexVenue, kind: RatioKind): string {
  const group = kind === "all_account" ? "全体" : venue === "okx" ? "精英" : "大户";
  return `${group} · ${KIND_METRIC[kind]}`;
}

export interface ConsensusText {
  readonly label: string;
  readonly hint: string;
  /** 方向记号；没有方向可言时为 null。 */
  readonly dir: Dir3 | null;
}

const CONSENSUS: Readonly<Record<TiltLabel, ConsensusText>> = {
  aligned_long: { label: "两所大户同步偏多", hint: "两所的持仓量口径都明显高于各自的历史水平", dir: 1 },
  aligned_short: { label: "两所大户同步偏空", hint: "两所的持仓量口径都明显低于各自的历史水平", dir: -1 },
  split: { label: "两所分歧", hint: "两所都明显偏离各自的历史水平，但方向相反", dir: 0 },
  neutral: { label: "没有明显共识", hint: "至少一所没有明显偏离自己的历史水平", dir: 0 },
};
const CONSENSUS_MISSING: ConsensusText = {
  label: "暂不判断",
  hint: "缺少至少一所的 z 值（历史不够、数据断更或场所停用）",
  dir: null,
};

export function consensusText(label: TiltLabel | null): ConsensusText {
  return label === null ? CONSENSUS_MISSING : CONSENSUS[label];
}

/** 某行的统计已经断更时，它停在哪一刻；还新鲜、或从没有过数据为 null。
 * 分位还在说明服务端仍当它是新的（用小时粒度顶替时允许更久），不标。 */
export function tiltStoppedAt(row: Pick<TiltRow, "as_of_ms" | "pctl">, blockAsOfMs: number): number | null {
  if (row.as_of_ms === null || row.pctl !== null) return null;
  return blockAsOfMs - row.as_of_ms > CHAIN_CONFIG.tiltStaleMs ? row.as_of_ms : null;
}

/** 需要自身历史才能算的列（变化、分位、z）：历史不够写「积累中」，场所停用或断更写「—」。 */
export function baselineValueText(value: number | null, disabled: boolean, format: (value: number) => string): string {
  if (value !== null) return format(value);
  return disabled ? DASH : ACCUMULATING;
}
