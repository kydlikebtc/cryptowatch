import { z } from "zod";

/** 与 packages/contract 保持一致的基础类型。改动前先看 docs/03-P0-实现规格.md 第 2 节。 */

export const EXCHANGES = ["binance", "okx"] as const;
export const ExchangeSchema = z.enum(EXCHANGES);
export type Exchange = z.infer<typeof ExchangeSchema>;

/** 阶段代码，顺序即判定优先级（PUMPING 最先）。 */
export const STAGE_CODES = ["PUMPING", "IGNITE", "STEALTH", "WASHOUT", "WATCH"] as const;
export const StageCodeSchema = z.enum(STAGE_CODES);
export type StageCode = z.infer<typeof StageCodeSchema>;

export const CrossPrioSchema = z.literal([1, 2, 3, 4]);
export type CrossPrio = z.infer<typeof CrossPrioSchema>;

export const NonEmptyString = z.string().min(1);
export const NonNegInt = z.int().min(0);
export const PositiveInt = z.int().positive();
export const NonNegNumber = z.number().min(0);
export const PositiveNumber = z.number().positive();
/** 0–100 的整数分。 */
export const Score = z.int().min(0).max(100);
/** 0–100 的百分数。 */
export const Pct100 = z.number().min(0).max(100);
/** UTC Unix 毫秒。 */
export const EpochMs = NonNegInt;
/** 0–1 的占比。 */
export const Share = z.number().min(0).max(1);

/** 严格升序（所以也不重复）。 */
export function isAscending(values: readonly number[]): boolean {
  return values.every((value, i) => i === 0 || value > (values[i - 1] as number));
}

/** 取值都在 order 里、按它的顺序、不重复。 */
export function followsOrder<T>(values: readonly T[], order: readonly T[]): boolean {
  const ranks = values.map((value) => order.indexOf(value));
  return !ranks.includes(-1) && isAscending(ranks);
}
