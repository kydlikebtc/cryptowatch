import { CrossTag, StageBadge } from "../../components/badges.tsx";
import type { SqueezeCandidate, SqueezeRules, UnpairedRow } from "../../contract/index.ts";
import { FACTOR_KEYS } from "../../contract/index.ts";
import { fmtDateTime, fmtPct, fmtRatio } from "../../lib/format.ts";
import { WatchToggle } from "../squeeze-alerts/WatchToggle.tsx";
import { missingLabels } from "./missingLabels.ts";
import { stageLabel } from "./stageLabel.ts";

export interface CandidateDetailProps {
  readonly candidate: SqueezeCandidate;
  readonly rules: SqueezeRules;
  /** 代号相同、但价差过大没有配对的标的。 */
  readonly unpaired: readonly UnpairedRow[];
  readonly colSpan: number;
}

/** 哪些因子没取到数据；旧快照没有这项记录，直说不知道。 */
function Missing({ candidate, rules }: Pick<CandidateDetailProps, "candidate" | "rules">) {
  const missing = missingLabels(candidate, rules);
  if (missing === null) return <p className="detail__muted">这份快照没有记录因子缺不缺数据。</p>;
  if (missing.length === 0) return null;
  return <p className="detail__muted">{`没取到数据：${missing.join("、")}。缺的部分按 0 分算，总分偏低。`}</p>;
}

function Peer({ candidate, rules, unpaired }: Omit<CandidateDetailProps, "colSpan">) {
  const apart = unpaired.find((row) => row[candidate.exchange].inst_id === candidate.inst_id);
  if (apart !== undefined) {
    return (
      <p className="detail__muted">
        {`两所都上榜，但 OKX 的价格比币安${apart.price_diff_pct > 0 ? "高" : "低"} ${fmtPct(Math.abs(apart.price_diff_pct), { digits: 1, signed: false })}，没有配对。`}
      </p>
    );
  }
  if (!candidate.is_dual || candidate.cross_tag === null || candidate.cross_prio === null) {
    return <p className="detail__muted">只在一所上榜，另一所没上榜或没有这个合约。</p>;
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
export function CandidateDetail({ candidate, rules, unpaired, colSpan }: CandidateDetailProps) {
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
            <Missing candidate={candidate} rules={rules} />
          </div>
          <div>
            <h3 className="detail__h">双所</h3>
            <Peer candidate={candidate} rules={rules} unpaired={unpaired} />
            <h3 className="detail__h">其它</h3>
            <p className="detail__muted num">
              大户多空 {fmtRatio(candidate.top_ls)} · 全体多空 {fmtRatio(candidate.glb_ls)} ·{" "}
              {candidate.inst_id} · 规则 {candidate.rule_version} · 更新于{" "}
              {fmtDateTime(candidate.updated_ms)}
            </p>
            <WatchToggle sym={candidate.sym} />
          </div>
        </div>
      </td>
    </tr>
  );
}
