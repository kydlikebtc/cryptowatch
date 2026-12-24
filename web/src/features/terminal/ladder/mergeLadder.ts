import type { LadderBlock, LadderCategory } from "../../../contract/index.ts";
import type { SourceSide } from "../sides.ts";

/**
 * 行情侧（ladder）与链上侧（chain_ladder）两块梯度数据拼成一份。纯函数，不改输入。
 *
 * - 类别与条目首尾相接，行情侧在前（同优先级时行情侧的条目先占位）。
 * - 现价、桶宽、视野取行情侧的，包括「行情侧没有现价」：链上侧用的是另一个场所的标记价，不拿来顶替。
 * - 只有一块时原样用它自己的。
 */
export interface MergedLadder {
  readonly block: LadderBlock;
  /** 类别 id → 来自哪一侧；某一侧过期时只压暗那一侧的条目。 */
  readonly sideOf: ReadonlyMap<string, SourceSide>;
  /** 两侧撞名的类别 id。契约不允许出现；真出现时保留行情侧的定义，条目不丢。 */
  readonly conflicts: readonly string[];
  /** 在场各侧的规则版本，行情侧在前；旧快照不知道版本，跳过。 */
  readonly ruleVersions: readonly string[];
}

function sidesOf(market: readonly LadderCategory[], chain: readonly LadderCategory[]): ReadonlyMap<string, SourceSide> {
  return new Map<string, SourceSide>([
    ...chain.map((category) => [category.id, "chain"] as const),
    // 后写的覆盖先写的：撞名时算行情侧的。
    ...market.map((category) => [category.id, "market"] as const),
  ]);
}

export function mergeLadders(market: LadderBlock | null, chain: LadderBlock | null): MergedLadder | null {
  const sideOf = sidesOf(market?.categories ?? [], chain?.categories ?? []);
  const versions = [market?.rule_version, chain?.rule_version];
  const ruleVersions = versions.filter((version) => version !== undefined && version !== null);
  if (market === null || chain === null) {
    const only = market ?? chain;
    return only === null ? null : { block: only, sideOf, conflicts: [], ruleVersions };
  }
  const known = new Set(market.categories.map((category) => category.id));
  const added = chain.categories.filter((category) => !known.has(category.id));
  return {
    block: {
      ...market,
      categories: [...market.categories, ...added],
      upcoming: [...market.upcoming, ...chain.upcoming],
      past: [...market.past, ...chain.past],
    },
    sideOf,
    conflicts: chain.categories.filter((category) => known.has(category.id)).map((category) => category.id),
    ruleVersions,
  };
}
