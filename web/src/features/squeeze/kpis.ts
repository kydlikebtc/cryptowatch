import type { SqueezeBlock, SqueezeCandidate, StageCode } from "../../contract/index.ts";

export interface ExchangeTotals {
  readonly binance: number;
  readonly okx: number;
  readonly total: number;
}

export interface SqueezeKpis {
  readonly universe: ExchangeTotals;
  readonly deepScanned: ExchangeTotals;
  /** 入榜候选数。 */
  readonly listed: number;
  readonly dualCount: number;
  readonly strongDualCount: number;
  readonly sCount: number;
  readonly aCount: number;
  readonly pumpingCount: number;
  readonly negFundingCount: number;
  readonly top: SqueezeCandidate | null;
}

export interface GradeConfig {
  readonly gradeS: StageCode;
  readonly gradeA: StageCode;
}

/** 双所标签的最高优先级（强共振）。 */
const STRONG_DUAL_PRIO = 4;

function totals(counts: { readonly binance: number; readonly okx: number }): ExchangeTotals {
  return { ...counts, total: counts.binance + counts.okx };
}

function countStage(candidates: readonly SqueezeCandidate[], stage: StageCode): number {
  return candidates.filter((c) => c.stage_code === stage).length;
}

/** 头号标的：总分最高；同分取 24h 成交额大的。 */
function pickTop(candidates: readonly SqueezeCandidate[]): SqueezeCandidate | null {
  return candidates.reduce<SqueezeCandidate | null>((best, c) => {
    if (best === null) return c;
    if (c.squeeze_score !== best.squeeze_score) return c.squeeze_score > best.squeeze_score ? c : best;
    return c.vol_24h_m > best.vol_24h_m ? c : best;
  }, null);
}

export function computeKpis(block: SqueezeBlock, grades: GradeConfig): SqueezeKpis {
  const { candidates, dual, run } = block;
  return {
    universe: totals(run.universe),
    deepScanned: totals(run.deep_scanned),
    listed: candidates.length,
    dualCount: dual.length,
    strongDualCount: dual.filter((row) => row.cross_prio === STRONG_DUAL_PRIO).length,
    sCount: countStage(candidates, grades.gradeS),
    aCount: countStage(candidates, grades.gradeA),
    pumpingCount: countStage(candidates, "PUMPING"),
    negFundingCount: candidates.filter((c) => c.funding_pct !== null && c.funding_pct < 0).length,
    top: pickTop(candidates),
  };
}
