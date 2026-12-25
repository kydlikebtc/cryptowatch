import type { LadderCategory } from "../../../contract/index.ts";
import { PANORAMA_CONFIG } from "../../panorama/config.ts";

/** 样式里有几个类别色（`.lcat--0` 到 `.lcat--7`）。 */
const COLORS = 8;

export interface CategoryStyle extends LadderCategory {
  /**
   * 色号。参考价位 / 已发生两侧各自从头取色：八个色够每一侧用，也和全景图里同一类别的颜色一致。
   * 颜色只是辅助，条目与开关上都有文字。
   */
  readonly color: number;
  /** 模型 / 公开聚合数据推算的类别：条目用虚线框，色标空心。 */
  readonly estimate: boolean;
  /** 所在的块已经过期：条目压暗。 */
  readonly stale: boolean;
}

/** 哪些类别属于推算，与全景图用同一份清单，免得两张图标得不一样。 */
function isEstimate(id: string): boolean {
  return (PANORAMA_CONFIG.estimateCategories as readonly string[]).includes(id);
}

/** 给每个类别配好色号与样式标记；顺序不变。 */
export function styleCategories(
  categories: readonly LadderCategory[],
  staleIds: ReadonlySet<string>,
): readonly CategoryStyle[] {
  return categories.map((category) => ({
    ...category,
    color: categories.filter((other) => other.side === category.side).indexOf(category) % COLORS,
    estimate: isEstimate(category.id),
    stale: staleIds.has(category.id),
  }));
}
