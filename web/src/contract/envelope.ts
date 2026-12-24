import { z } from "zod";

import { CexPositionsBlockSchema } from "./cexPositions.ts";
import { CoreBlockSchema } from "./core.ts";
import { DerivativesBlockSchema } from "./derivatives.ts";
import { HlPositionsBlockSchema } from "./hlPositions.ts";
import { LadderBlockSchema } from "./ladder.ts";
import { LiqEstBlockSchema } from "./liqEst.ts";
import { MacroBlockSchema } from "./macro.ts";
import { MarketBlockSchema } from "./market.ts";
import { OptionsBlockSchema } from "./options.ts";
import { PanoramaBlockSchema } from "./panorama.ts";
import { PivotsBlockSchema } from "./pivots.ts";
import { EpochMs, NonEmptyString, PositiveInt } from "./primitives.ts";
import { RangeBlockSchema } from "./range.ts";
import { ScoreBlockSchema } from "./score.ts";
import { SentinelStatsBlockSchema } from "./sentinelStats.ts";
import { SentinelsBlockSchema } from "./sentinels.ts";
import { SqueezeBlockSchema } from "./squeeze.ts";
import { StructureBlockSchema } from "./structure.ts";

/**
 * 页面认识的 schema 主版本。同一主版本内服务端只会加字段（下面的对象 schema 都会忽略不认识的键），
 * 主版本变了说明字段含义或结构不兼容，必须明确报「版本不兼容」而不是一堆字段错误。
 */
export const SUPPORTED_SCHEMA_MAJORS = {
  squeeze: [1],
  core: [1],
  market: [1],
  derivatives: [1],
  structure: [1],
  options: [1],
  ladder: [1],
  macro: [1],
  range: [1],
  pivots: [1],
  sentinels: [1],
  hl_positions: [1],
  cex_positions: [1],
  liq_est: [1],
  panorama: [1],
  chain_ladder: [1],
  chain_sentinels: [1],
  score: [1],
  sentinel_stats: [1],
  chain_sentinel_stats: [1],
} as const;

const SCHEMA_VERSION_PATTERN = /^([a-z][a-z0-9_]*)-(\d+)\.(\d+)$/;

const ContentHash = z.string().regex(/^[0-9a-f]{64}$/);

function envelopeSchema<T extends z.ZodType>(payload: T) {
  return z.object({
    block: NonEmptyString,
    schema_version: NonEmptyString,
    /** 计算节点生成时刻（UTC 毫秒）。 */
    generated_ms: EpochMs,
    /** 预期更新间隔（秒），前端据此判断延迟。 */
    cadence_s: PositiveInt,
    /** sha256(payload 的规范 JSON)，同时用作 ETag。 */
    content_hash: ContentHash,
    payload,
  });
}

export const SqueezeEnvelopeSchema = envelopeSchema(SqueezeBlockSchema);
export const CoreEnvelopeSchema = envelopeSchema(CoreBlockSchema);

export const MarketEnvelopeSchema = envelopeSchema(MarketBlockSchema);
export const DerivativesEnvelopeSchema = envelopeSchema(DerivativesBlockSchema);
export const StructureEnvelopeSchema = envelopeSchema(StructureBlockSchema);
export const OptionsEnvelopeSchema = envelopeSchema(OptionsBlockSchema);
export const LadderEnvelopeSchema = envelopeSchema(LadderBlockSchema);
export const MacroEnvelopeSchema = envelopeSchema(MacroBlockSchema);
export const RangeEnvelopeSchema = envelopeSchema(RangeBlockSchema);
export const PivotsEnvelopeSchema = envelopeSchema(PivotsBlockSchema);
export const SentinelsEnvelopeSchema = envelopeSchema(SentinelsBlockSchema);
export const ScoreEnvelopeSchema = envelopeSchema(ScoreBlockSchema);
export const SentinelStatsEnvelopeSchema = envelopeSchema(SentinelStatsBlockSchema);

export const HlPositionsEnvelopeSchema = envelopeSchema(HlPositionsBlockSchema);
export const CexPositionsEnvelopeSchema = envelopeSchema(CexPositionsBlockSchema);
export const LiqEstEnvelopeSchema = envelopeSchema(LiqEstBlockSchema);
export const PanoramaEnvelopeSchema = envelopeSchema(PanoramaBlockSchema);
/** 链上持仓层的梯度条目与哨兵事件，payload 结构与 ladder / sentinels 相同。 */
export const ChainLadderEnvelopeSchema = envelopeSchema(LadderBlockSchema);
export const ChainSentinelsEnvelopeSchema = envelopeSchema(SentinelsBlockSchema);
/** 链上哨兵的事后表现，payload 结构与 sentinel_stats 相同。 */
export const ChainSentinelStatsEnvelopeSchema = envelopeSchema(SentinelStatsBlockSchema);

export type SqueezeEnvelope = z.infer<typeof SqueezeEnvelopeSchema>;
export type CoreEnvelope = z.infer<typeof CoreEnvelopeSchema>;
export type MarketEnvelope = z.infer<typeof MarketEnvelopeSchema>;
export type DerivativesEnvelope = z.infer<typeof DerivativesEnvelopeSchema>;
export type StructureEnvelope = z.infer<typeof StructureEnvelopeSchema>;
export type OptionsEnvelope = z.infer<typeof OptionsEnvelopeSchema>;
export type LadderEnvelope = z.infer<typeof LadderEnvelopeSchema>;
export type MacroEnvelope = z.infer<typeof MacroEnvelopeSchema>;
export type RangeEnvelope = z.infer<typeof RangeEnvelopeSchema>;
export type PivotsEnvelope = z.infer<typeof PivotsEnvelopeSchema>;
export type SentinelsEnvelope = z.infer<typeof SentinelsEnvelopeSchema>;
export type HlPositionsEnvelope = z.infer<typeof HlPositionsEnvelopeSchema>;
export type CexPositionsEnvelope = z.infer<typeof CexPositionsEnvelopeSchema>;
export type LiqEstEnvelope = z.infer<typeof LiqEstEnvelopeSchema>;
export type PanoramaEnvelope = z.infer<typeof PanoramaEnvelopeSchema>;
export type ChainLadderEnvelope = z.infer<typeof ChainLadderEnvelopeSchema>;
export type ChainSentinelsEnvelope = z.infer<typeof ChainSentinelsEnvelopeSchema>;
export type ScoreEnvelope = z.infer<typeof ScoreEnvelopeSchema>;
export type SentinelStatsEnvelope = z.infer<typeof SentinelStatsEnvelopeSchema>;
export type ChainSentinelStatsEnvelope = z.infer<typeof ChainSentinelStatsEnvelopeSchema>;

/** BTC 终端页用到的块（P1 六个 + P2 结构引擎与哨兵三个 + P3 链上持仓层六个 + P4 两个 + P5 一个）。 */
export const TERMINAL_BLOCK_NAMES = [
  "market",
  "score", // P4：KPI 条里的评分卡
  "derivatives",
  "structure",
  "options",
  "ladder",
  "macro",
  "range",
  "pivots",
  "sentinel_stats", // P4：哨兵流的历史统计徽标与体检抽屉
  "sentinels",
  "hl_positions",
  "cex_positions",
  "liq_est",
  "panorama",
  "chain_ladder",
  "chain_sentinel_stats", // P5：链上哨兵的历史统计，与 sentinel_stats 合并显示
  "chain_sentinels",
] as const;
export type TerminalBlockName = (typeof TERMINAL_BLOCK_NAMES)[number];

/** P4 新增的块（都已在 TERMINAL_BLOCK_NAMES 里）。计算节点没升级时它们没有数据，只影响各自的卡片。 */
export const P4_BLOCK_NAMES = ["score", "sentinel_stats"] as const satisfies readonly TerminalBlockName[];

/** P5 新增的块（已在 TERMINAL_BLOCK_NAMES 里）；链上服务没升级时没有数据，只影响链上哨兵的统计徽标。 */
export const P5_BLOCK_NAMES = ["chain_sentinel_stats"] as const satisfies readonly TerminalBlockName[];

export const BLOCK_NAMES = ["squeeze", "core", ...TERMINAL_BLOCK_NAMES] as const;
export type BlockName = (typeof BLOCK_NAMES)[number];

export interface EnvelopeByBlock {
  readonly squeeze: SqueezeEnvelope;
  readonly core: CoreEnvelope;
  readonly market: MarketEnvelope;
  readonly derivatives: DerivativesEnvelope;
  readonly structure: StructureEnvelope;
  readonly options: OptionsEnvelope;
  readonly ladder: LadderEnvelope;
  readonly macro: MacroEnvelope;
  readonly range: RangeEnvelope;
  readonly pivots: PivotsEnvelope;
  readonly sentinels: SentinelsEnvelope;
  readonly hl_positions: HlPositionsEnvelope;
  readonly cex_positions: CexPositionsEnvelope;
  readonly liq_est: LiqEstEnvelope;
  readonly panorama: PanoramaEnvelope;
  readonly chain_ladder: ChainLadderEnvelope;
  readonly chain_sentinels: ChainSentinelsEnvelope;
  readonly score: ScoreEnvelope;
  readonly sentinel_stats: SentinelStatsEnvelope;
  readonly chain_sentinel_stats: ChainSentinelStatsEnvelope;
}

/** 信封共有的字段（不关心 payload 时用）。 */
export type AnyEnvelope = EnvelopeByBlock[BlockName];

export const ENVELOPE_SCHEMAS = {
  squeeze: SqueezeEnvelopeSchema,
  core: CoreEnvelopeSchema,
  market: MarketEnvelopeSchema,
  derivatives: DerivativesEnvelopeSchema,
  structure: StructureEnvelopeSchema,
  options: OptionsEnvelopeSchema,
  ladder: LadderEnvelopeSchema,
  macro: MacroEnvelopeSchema,
  range: RangeEnvelopeSchema,
  pivots: PivotsEnvelopeSchema,
  sentinels: SentinelsEnvelopeSchema,
  hl_positions: HlPositionsEnvelopeSchema,
  cex_positions: CexPositionsEnvelopeSchema,
  liq_est: LiqEstEnvelopeSchema,
  panorama: PanoramaEnvelopeSchema,
  chain_ladder: ChainLadderEnvelopeSchema,
  chain_sentinels: ChainSentinelsEnvelopeSchema,
  score: ScoreEnvelopeSchema,
  sentinel_stats: SentinelStatsEnvelopeSchema,
  chain_sentinel_stats: ChainSentinelStatsEnvelopeSchema,
} as const;

const SCHEMAS = ENVELOPE_SCHEMAS;

/** 最多保留多少条校验问题，避免日志被刷屏。 */
const MAX_ISSUES = 12;

/** 信封不符合契约（字段缺失、类型不对、块名不符）。 */
export class ContractError extends Error {
  readonly block: BlockName;
  readonly issues: readonly string[];

  constructor(block: BlockName, issues: readonly string[]) {
    super(`${block} 块不符合契约：${issues[0] ?? "未知问题"}`);
    this.name = "ContractError";
    this.block = block;
    this.issues = issues;
  }
}

/** schema_version 的主版本不在页面支持的范围内（或格式认不出来）。 */
export class SchemaVersionError extends ContractError {
  readonly received: string;
  readonly supportedMajors: readonly number[];

  constructor(block: BlockName, received: string, supportedMajors: readonly number[]) {
    const supported = supportedMajors.map((major) => `${block}-${major}.x`).join(" / ");
    super(block, [`schema_version: 服务端为 "${received}"，当前页面只支持 ${supported}`]);
    this.name = "SchemaVersionError";
    this.received = received;
    this.supportedMajors = supportedMajors;
  }
}

/** 先于字段校验检查版本：版本不对时字段错误没有参考价值。读不到版本号的交给后面的字段校验去报。 */
function assertSupportedVersion(block: BlockName, raw: unknown): void {
  if (typeof raw !== "object" || raw === null) return;
  const version = (raw as { schema_version?: unknown }).schema_version;
  if (typeof version !== "string") return;
  const supported: readonly number[] = SUPPORTED_SCHEMA_MAJORS[block];
  const match = SCHEMA_VERSION_PATTERN.exec(version);
  if (match?.[1] !== block || !supported.includes(Number(match[2]))) {
    throw new SchemaVersionError(block, version, supported);
  }
}

function describeIssues(error: z.ZodError): readonly string[] {
  return error.issues
    .slice(0, MAX_ISSUES)
    .map((issue) => `${issue.path.join(".") || "(根)"}: ${issue.message}`);
}

/** 校验并返回带类型的信封；版本不兼容抛 SchemaVersionError，其余不符抛 ContractError。 */
export function parseEnvelope<N extends BlockName>(block: N, raw: unknown): EnvelopeByBlock[N] {
  assertSupportedVersion(block, raw);
  const result = SCHEMAS[block].safeParse(raw);
  if (!result.success) throw new ContractError(block, describeIssues(result.error));
  if (result.data.block !== block) {
    throw new ContractError(block, [`block: 期望 "${block}"，实际 "${result.data.block}"`]);
  }
  return result.data as EnvelopeByBlock[N];
}
