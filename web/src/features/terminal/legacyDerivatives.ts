import type { DerivativesBlock } from "../../contract/index.ts";

/**
 * 是不是 derivatives-1.0 的旧快照（回放时会遇到）：1.1 起 `flow_windows` 恒有三行，旧快照没有。
 * 那时的 OI 合计与基差告警是另一套口径，卡片小字要按当时的写。
 */
export function isLegacyDerivatives(block: DerivativesBlock): boolean {
  return block.flow_windows.length === 0;
}
