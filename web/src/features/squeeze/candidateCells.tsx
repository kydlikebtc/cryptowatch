import { StageBadge } from "../../components/badges.tsx";
import { Num } from "../../components/Num.tsx";
import type { SqueezeCandidate, SqueezeRules } from "../../contract/index.ts";
import { fmtDateTime, fmtFunding, toneOf } from "../../lib/format.ts";
import { FactorBar } from "./FactorBar.tsx";
import { missingLabels } from "./missingLabels.ts";
import { stageStay } from "./stageStay.ts";

/** 阶段徽标，后面写停留了多久；旧快照或没有记录时只有徽标。 */
export function StageCell({ c }: { readonly c: SqueezeCandidate }) {
  const stay = stageStay(c);
  return (
    <>
      <StageBadge code={c.stage_code} label={c.stage_label} />
      {stay === null ? null : (
        <span className="stay" title={`雷达自 ${fmtDateTime(c.stage_entered_ms)} 起看到它处于「${c.stage_label}」`}>
          {stay}
        </span>
      )}
    </>
  );
}

/** 分数档位只用于着色：达到潜伏线为高，达到入榜线为中。阈值来自规则。 */
function scoreTier(score: number, rules: SqueezeRules): "hi" | "mid" | "lo" {
  if (score >= rules.stage_thresholds.stealth_score_gte) return "hi";
  if (score >= rules.list_min_score) return "mid";
  return "lo";
}

/** 总分与因子条；有因子缺数据时写明分数偏低：缺的项按 0 分算。 */
export function ScoreCell({ c, rules }: { readonly c: SqueezeCandidate; readonly rules: SqueezeRules }) {
  const missing = missingLabels(c, rules) ?? [];
  return (
    <>
      <div className="scorecell">
        <span className={`score score--${scoreTier(c.squeeze_score, rules)} num`}>{c.squeeze_score}</span>
        <FactorBar scores={c.factor_scores} factors={rules.factors} cap={rules.score_cap} />
      </div>
      {missing.length === 0 ? null : (
        <span className="outcome__range" title={`没取到数据：${missing.join("、")}`}>
          缺 {missing.length} 项，分数偏低
        </span>
      )}
    </>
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
