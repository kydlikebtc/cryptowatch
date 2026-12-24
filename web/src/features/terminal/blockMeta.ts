import { useBlock, useNow } from "../../app/hooks.ts";
import { APP_CONFIG } from "../../config.ts";
import type { EnvelopeByBlock, TerminalBlockName } from "../../contract/index.ts";
import { confirmedMsOf } from "../../data/blockStore.ts";
import type { BlockState } from "../../data/blockStore.ts";
import { ageLevel } from "../health/health.ts";
import type { AgeLevel } from "../health/health.ts";

/** 终端页各块的中文名（卡片标题之外的提示文案用）。 */
export const TERMINAL_BLOCK_LABEL: Readonly<Record<TerminalBlockName, string>> = {
  market: "行情概览",
  score: "综合评分",
  derivatives: "衍生品",
  structure: "成交量结构",
  options: "期权",
  ladder: "价格梯度",
  macro: "宏观",
  range: "动态箱体与波段",
  pivots: "拐点",
  sentinel_stats: "哨兵体检",
  sentinels: "哨兵",
  hl_positions: "HL 持仓层",
  cex_positions: "CEX 估算持仓",
  liq_est: "清算估算带",
  panorama: "主战区全景",
  chain_ladder: "链上梯度",
  chain_sentinel_stats: "链上哨兵体检",
  chain_sentinels: "链上哨兵",
};

export interface BlockView<N extends TerminalBlockName> {
  readonly state: BlockState<N>;
  readonly payload: EnvelopeByBlock[N]["payload"] | null;
  /** 数据年龄等级；没有数据时为 null。 */
  readonly level: AgeLevel | null;
  readonly nowMs: number;
}

/**
 * 订阅一个块，并按 P0 的规则（cadence 的 1.5 倍 / 3 倍）算出延迟 / 过期。
 * 刚回到这个页面、旧数据还在对账时（status 为 loading）不下结论：变旧是因为页面之前没在拉。
 */
export function useBlockView<N extends TerminalBlockName>(name: N): BlockView<N> {
  const state = useBlock(name);
  const nowMs = useNow(APP_CONFIG.health.tickMs);
  const envelope = state.envelope;
  const confirmedMs = confirmedMsOf(state);
  const level =
    envelope === null || confirmedMs === null || state.status === "loading"
      ? null
      : ageLevel(confirmedMs, envelope.cadence_s, nowMs, APP_CONFIG.health);
  const payload = envelope === null ? null : (envelope.payload as EnvelopeByBlock[N]["payload"]);
  return { state, payload, level, nowMs };
}
