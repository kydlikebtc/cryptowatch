import { useBlock, useNow } from "../../app/hooks.ts";
import { APP_CONFIG } from "../../config.ts";
import type { ScoreBlock } from "../../contract/index.ts";
import { confirmedMsOf } from "../../data/blockStore.ts";
import type { BlockState } from "../../data/blockStore.ts";
import { ageLevel } from "../health/health.ts";
import type { AgeLevel } from "../health/health.ts";

export interface ScoreBlockView {
  readonly state: BlockState<"score">;
  readonly payload: ScoreBlock | null;
  /** 数据年龄等级；没有数据、或刚回到页面还在对账时为 null（规则同终端页其余卡片）。 */
  readonly level: AgeLevel | null;
  readonly nowMs: number;
}

/** 订阅 score 块，并按 cadence 的 1.5 倍 / 3 倍判断延迟与过期。 */
export function useScoreView(): ScoreBlockView {
  const state = useBlock("score");
  const nowMs = useNow(APP_CONFIG.health.tickMs);
  const { envelope } = state;
  const confirmedMs = confirmedMsOf(state);
  const level =
    envelope === null || confirmedMs === null || state.status === "loading"
      ? null
      : ageLevel(confirmedMs, envelope.cadence_s, nowMs, APP_CONFIG.health);
  return { state, payload: envelope?.payload ?? null, level, nowMs };
}
