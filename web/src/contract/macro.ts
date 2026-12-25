import { z } from "zod";

import { EpochMs, NonEmptyString } from "./primitives.ts";

/**
 * macro 块（`macro-1.1`，cadence 3600s）。1.1 新增的键（kv / note / attribution / stale / events）
 * 都带默认值，1.0 的 payload 仍能解析。
 */

export const MACRO_EVENT_KINDS = ["fomc", "cpi", "nfp", "ppi", "gdp", "pce"] as const;
export type MacroEventKind = (typeof MACRO_EVENT_KINDS)[number];

export const MAX_MACRO_EVENTS = 12;

/**
 * 宏观条目。available=false 时 value 为 null 且 reason 说明原因（未接入 / 拉取失败）；
 * 「本轮没拉到、保留上次的值」是 available=true 且 stale=true。
 */
export const MacroItemSchema = z.object({
  id: NonEmptyString,
  title: NonEmptyString,
  available: z.boolean(),
  reason: z.string().nullable(),
  value: z.number().nullable(),
  /** value 的单位，如 "usd_bn"（十亿美元）。 */
  unit: z.string().nullable(),
  change_7d_pct: z.number().nullable(),
  as_of_ms: EpochMs.nullable(),
  source: z.string().nullable(),
  /** 附加明细：[键, 值]，都是已格式化的字符串。 */
  kv: z.array(z.tuple([z.string(), z.string()])).default([]),
  /** 口径小字，原样显示。 */
  note: z.string().nullable().default(null),
  /** 许可要求的署名，原样显示。 */
  attribution: z.string().nullable().default(null),
  stale: z.boolean().default(false),
});
export type MacroItem = z.infer<typeof MacroItemSchema>;

/** 经济日历上的一个未来事件：只有日程，没有预期值与实际值。 */
export const MacroEventSchema = z.object({
  id: NonEmptyString,
  kind: z.enum(MACRO_EVENT_KINDS),
  title: NonEmptyString,
  ts_ms: EpochMs,
  importance: z.enum(["high", "med"]),
  /** 官方尚未确认的暂定日期。 */
  tentative: z.boolean(),
  /** 本轮在线核对过官方日程；false 只说明这一轮没核对成，不等于没校验过，页面不拿它判断。 */
  verified: z.boolean(),
  /** 最近一次核对成功的时刻；从未核对过为 null，这时才显示「日程未校验」。 */
  verified_ms: EpochMs.nullable(),
  source: NonEmptyString,
});
export type MacroEvent = z.infer<typeof MacroEventSchema>;

export const MacroBlockSchema = z.object({
  items: z.array(MacroItemSchema),
  /** 未来 45 天内的事件，按 ts_ms 升序。 */
  events: z.array(MacroEventSchema).max(MAX_MACRO_EVENTS).default([]),
});
export type MacroBlock = z.infer<typeof MacroBlockSchema>;
