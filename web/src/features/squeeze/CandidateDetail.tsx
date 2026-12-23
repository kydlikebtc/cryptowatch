import { CrossTag, StageBadge } from "../../components/badges.tsx";
import type { SqueezeCandidate, SqueezeRules } from "../../contract/index.ts";
import { FACTOR_KEYS } from "../../contract/index.ts";
import { fmtDateTime, fmtRatio } from "../../lib/format.ts";

export interface CandidateDetailProps {
  readonly candidate: SqueezeCandidate;
  readonly rules: SqueezeRules;
  readonly colSpan: number;
}

function stageLabel(rules: SqueezeRules, code: string): string {
  return rules.stages.find((stage) => stage.code === code)?.label ?? code;
}

function Peer({ candidate, rules }: Omit<CandidateDetailProps, "colSpan">) {
  if (!candidate.is_dual || candidate.cross_tag === null || candidate.cross_prio === null) {
    return <p className="detail__muted">只在一所入围。</p>;
  }
  return (
    <div className="detail__peer">
      <CrossTag tag={candidate.cross_tag} prio={candidate.cross_prio} />
      {candidate.peer_stage === null ? null : (
        <span>
          另一所：
          <StageBadge code={candidate.peer_stage} label={stageLabel(rules, candidate.peer_stage)} compact />
          <span className="num"> {candidate.peer_score ?? "—"} 分</span>
        </span>
      )}
    </div>
  );
}

/** 展开行：触发条件、操作提示、因子得分与双所信息。 */
export function CandidateDetail({ candidate, rules, colSpan }: CandidateDetailProps) {
  return (
    <tr className="detail" data-testid="candidate-detail">
      <td colSpan={colSpan}>
        <div className="detail__grid">
          <div>
            <h3 className="detail__h">触发条件</h3>
            {candidate.triggers.length === 0 ? (
              <p className="detail__muted">没有命中任何因子。</p>
            ) : (
              <ul className="detail__list">
                {candidate.triggers.map((trigger) => (
                  <li key={trigger}>{trigger}</li>
                ))}
              </ul>
            )}
          </div>
          <div>
            <h3 className="detail__h">提示</h3>
            <p className="detail__hint">{candidate.action_hint}</p>
            <h3 className="detail__h">因子得分</h3>
            <p className="detail__factors num">
              {FACTOR_KEYS.map((key) => (
                <span key={key} className={`fchip fchip--${key}`}>
                  {rules.factors[key].label} {candidate.factor_scores[key]}
                </span>
              ))}
            </p>
          </div>
          <div>
            <h3 className="detail__h">双所</h3>
            <Peer candidate={candidate} rules={rules} />
            <h3 className="detail__h">其它</h3>
            <p className="detail__muted num">
              大户多空 {fmtRatio(candidate.top_ls)} · 全体多空 {fmtRatio(candidate.glb_ls)} ·{" "}
              {candidate.inst_id} · 规则 {candidate.rule_version} · 更新于{" "}
              {fmtDateTime(candidate.updated_ms)}
            </p>
          </div>
        </div>
      </td>
    </tr>
  );
}
