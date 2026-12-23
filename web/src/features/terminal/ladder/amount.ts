import { fmtUsdM } from "../../../lib/format.ts";

/** 金额只是下限的类别：CEX 估算批次的规模是小时内对冲之后的净增量，只能说「不少于」。 */
const LOWER_BOUND_CATS: ReadonlySet<string> = new Set(["cex_batch"]);

/** 梯度条目的名义金额；只是下限的带「≥」，免得与实测金额直接相比。 */
export function ladderAmountText(cat: string, amountM: number): string {
  return `${LOWER_BOUND_CATS.has(cat) ? "≥ " : ""}${fmtUsdM(amountM)}`;
}
