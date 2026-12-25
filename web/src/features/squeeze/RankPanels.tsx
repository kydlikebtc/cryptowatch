import type { ReactNode } from "react";

import { ExchangeTag, StageBadge } from "../../components/badges.tsx";
import { ExtLink } from "../../components/ExtLink.tsx";
import { Num } from "../../components/Num.tsx";
import { Panel } from "../../components/Panel.tsx";
import { StateView } from "../../components/StateView.tsx";
import { APP_CONFIG } from "../../config.ts";
import type { SqueezeBlock, SqueezeCandidate } from "../../contract/index.ts";
import { fmtFunding, fmtPct, toneOf } from "../../lib/format.ts";
import { topOiSurge, topPowderKegs } from "./rankings.ts";

interface RankListProps {
  readonly rows: readonly SqueezeCandidate[];
  /** 主指标：返回展示文本与 0–1 的条长。 */
  readonly metric: (c: SqueezeCandidate, max: number) => { node: ReactNode; ratio: number };
  readonly magnitude: (c: SqueezeCandidate) => number;
  readonly secondary: (c: SqueezeCandidate) => ReactNode;
}

const METER_W = 100;
const METER_H = 4;

function Meter({ ratio }: { readonly ratio: number }) {
  const width = Math.max(0, Math.min(1, ratio)) * METER_W;
  return (
    <svg className="meter" viewBox={`0 0 ${METER_W} ${METER_H}`} preserveAspectRatio="none" aria-hidden="true">
      <rect className="meter__track" x={0} y={0} width={METER_W} height={METER_H} />
      <rect className="meter__fill" x={0} y={0} width={width} height={METER_H} />
    </svg>
  );
}

function RankList({ rows, metric, magnitude, secondary }: RankListProps) {
  const max = rows.reduce((m, c) => Math.max(m, magnitude(c)), 0);
  return (
    <ol className="rank">
      {rows.map((c, index) => {
        const { node, ratio } = metric(c, max);
        return (
          <li key={`${c.exchange}:${c.inst_id}`} className="rank__item">
            <span className="rank__no num">{index + 1}</span>
            <span className="rank__sym">
              <ExtLink href={c.trade_url} className="symcell__sym">
                {c.sym}
              </ExtLink>
              <ExchangeTag exchange={c.exchange} />
            </span>
            <StageBadge code={c.stage_code} label={c.stage_label} compact />
            <span className="rank__secondary">{secondary(c)}</span>
            <span className="rank__metric">
              {node}
              <Meter ratio={ratio} />
            </span>
          </li>
        );
      })}
    </ol>
  );
}

function ratioOf(value: number, max: number): number {
  return max > 0 ? value / max : 0;
}

/** 48h OI 暴增榜与逼空火药桶榜，并排展示。 */
export function RankPanels({ block }: { readonly block: SqueezeBlock }) {
  const { oiSurgeTopN, powderKegTopN } = APP_CONFIG.squeeze;
  const surge = topOiSurge(block.candidates, oiSurgeTopN);
  const kegs = topPowderKegs(block.candidates, {
    limit: powderKegTopN,
    minScore: block.rules.list_min_score,
  });
  return (
    <div className="pair">
      <Panel title={`48h OI 暴增 Top${oiSurgeTopN}`} meta="按 48 小时持仓价值增幅，含涨价" resetKey={block}>
        {surge.length === 0 ? (
          <StateView kind="empty" title="暂无 OI 正增长的标的" />
        ) : (
          <RankList
            rows={surge}
            magnitude={(c) => c.doi_48h_pct ?? 0}
            metric={(c, max) => ({
              node: <Num tone="up">{fmtPct(c.doi_48h_pct, { digits: 1 })}</Num>,
              ratio: ratioOf(c.doi_48h_pct ?? 0, max),
            })}
            secondary={(c) => <Num>{c.squeeze_score} 分</Num>}
          />
        )}
      </Panel>
      <Panel
        title={`逼空火药桶 Top${powderKegTopN}`}
        meta={`负费率且总分 ≥ ${block.rules.list_min_score}`}
        resetKey={block}
      >
        {kegs.length === 0 ? (
          <StateView kind="empty" title="暂无负费率的高分标的" />
        ) : (
          <RankList
            rows={kegs}
            magnitude={(c) => c.squeeze_score}
            metric={(c, max) => ({
              node: <Num>{c.squeeze_score} 分</Num>,
              ratio: ratioOf(c.squeeze_score, max),
            })}
            secondary={(c) => <Num tone={toneOf(c.funding_pct)}>{fmtFunding(c.funding_pct)}</Num>}
          />
        )}
      </Panel>
    </div>
  );
}
