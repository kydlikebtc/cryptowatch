import { z } from "zod";

import {
  EpochMs,
  NonEmptyString,
  NonNegInt,
  PositiveNumber,
} from "./primitives.ts";
import { Dir3Schema } from "./range.ts";

/**
 * sentinels 块（`sentinels-1.0`，cadence 60s）：哨兵事件流。
 * 与 packages/contract 的 sentinels.py 一一对应。事件文案来自服务端，页面一律按纯文本渲染。
 */

export const SENTINEL_CATS = [
  "structure",
  "market",
  "derivatives",
  "positioning",
  "options",
  "system",
] as const;
export const SentinelCatSchema = z.enum(SENTINEL_CATS);
export type SentinelCat = z.infer<typeof SentinelCatSchema>;

/** 严重度由低到高；下标可直接比较大小。 */
export const SEVERITIES = ["info", "warn", "alert"] as const;
export const SeveritySchema = z.enum(SEVERITIES);
export type Severity = z.infer<typeof SeveritySchema>;

/** 块里最多带多少条事件。 */
export const MAX_BLOCK_EVENTS = 40;

export const SentinelEventSchema = z.object({
  /** sha256("{dedup_key}|{ts_ms}") 的前 16 个十六进制字符；页面只当作稳定的键使用，不重算。 */
  id: z.string().regex(/^[0-9a-f]{16}$/),
  ts_ms: EpochMs,
  cat: SentinelCatSchema,
  rule_id: NonEmptyString,
  rule_version: NonEmptyString,
  dir: Dir3Schema,
  severity: SeveritySchema,
  /** 事件产生时的现价；取不到为 null。 */
  price: PositiveNumber.nullable(),
  title: NonEmptyString,
  /** 要点行，每行一句。 */
  lines: z.array(z.string()),
  /** 当前 4H 箱体 / 破位状态的一句话；结构数据不可用时为 null。 */
  context: z.string().nullable(),
  /** 明细，[键, 值] 对。 */
  kv: z.array(z.tuple([z.string(), z.string()])),
  dedup_key: NonEmptyString,
});
export type SentinelEvent = z.infer<typeof SentinelEventSchema>;

/** 一个类别近 24 小时的事件数（含没进 events 的）。 */
export const CatCountSchema = z.object({
  cat: SentinelCatSchema,
  name: NonEmptyString,
  n: NonNegInt,
});
export type CatCount = z.infer<typeof CatCountSchema>;

export const SentinelsBlockSchema = z.object({
  /** 最近 40 条，按 ts_ms 降序（最新在前）。 */
  events: z.array(SentinelEventSchema).max(MAX_BLOCK_EVENTS),
  counts_24h: z.array(CatCountSchema),
  rule_version: NonEmptyString,
});
export type SentinelsBlock = z.infer<typeof SentinelsBlockSchema>;
