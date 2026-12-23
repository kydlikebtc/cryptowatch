import { Num } from "../../components/Num.tsx";
import type { SqueezeCandidate, SqueezeRules } from "../../contract/index.ts";
import { fmtFunding, toneOf } from "../../lib/format.ts";
import { FactorBar } from "./FactorBar.tsx";

/** 分数档位只用于着色：达到潜伏线为高，达到入榜线为中。阈值来自规则。 */
function scoreTier(score: number, rules: SqueezeRules): "hi" | "mid" | "lo" {
  if (score >= rules.stage_thresholds.stealth_score_gte) return "hi";
  if (score >= rules.list_min_score) return "mid";
  return "lo";
}

export function ScoreCell({ c, rules }: { readonly c: SqueezeCandidate; readonly rules: SqueezeRules }) {
  return (
    <div className="scorecell">
      <span className={`score score--${scoreTier(c.squeeze_score, rules)} num`}>{c.squeeze_score}</span>
      <FactorBar scores={c.factor_scores} factors={rules.factors} cap={rules.score_cap} />
    </div>
  );
}

export function FundingCell({ c }: { readonly c: SqueezeCandidate }) {
  return (
    <>
      <Num tone={toneOf(c.funding_pct)}>{fmtFunding(c.funding_pct)}</Num>
      {c.fr_int_h === null ? null : <span className="unit">/{c.fr_int_h}h</span>}
    </>
  );
}
