import { InfoTip } from "../../../components/InfoTip.tsx";
import { Num, Pct } from "../../../components/Num.tsx";
import type { HlPositionsBlock, PnlQuadrant } from "../../../contract/index.ts";
import { fmtInt, fmtPct, fmtUsdM, toneOf } from "../../../lib/format.ts";
import { fmtLevel, fmtUsdMSigned } from "../../../lib/formatMarket.ts";
import { BlockPanel } from "../../terminal/BlockPanel.tsx";
import { SegmentBar } from "../shared/Bars.tsx";
import { EvidenceLine, WhyMissing } from "../shared/Evidence.tsx";
import { QUADRANT_TEXT, mapMissingReason } from "./hlModel.ts";

const TOP_BAND_HINT = "名义额最大的一条 $1,000 成本带的下沿";

function shareText(quadrant: PnlQuadrant): string {
  return fmtPct(quadrant.share_pct, { digits: 1, signed: false });
}

function QuadrantTile({ quadrant }: { readonly quadrant: PnlQuadrant }) {
  const name = QUADRANT_TEXT[quadrant.id];
  return (
    <div className="quad__tile" role="group" aria-label={name}>
      <div className="quad__name">
        <svg className="quad__swatch" aria-hidden="true">
          <rect className={`cseg cseg--${quadrant.id}`} width="100%" height="100%" />
        </svg>
        {name}
        <span className="num quad__share">{shareText(quadrant)}</span>
      </div>
      <div className="quad__ntl num">{fmtUsdM(quadrant.ntl_usd_m)}</div>
      <dl className="quad__kv">
        <div>
          <dt>浮盈亏</dt>
          <dd>
            <Num tone={toneOf(quadrant.upnl_usd_m)}>{fmtUsdMSigned(quadrant.upnl_usd_m)}</Num>
          </dd>
        </div>
        <div>
          <dt>户数</dt>
          <dd className="num">{fmtInt(quadrant.n)}</dd>
        </div>
        <div title={TOP_BAND_HINT}>
          <dt>
            <InfoTip text={TOP_BAND_HINT}>最集中于</InfoTip>
          </dt>
          <dd className="num">{quadrant.top_band_lo === null ? "—" : `${fmtLevel(quadrant.top_band_lo)} 起`}</dd>
        </div>
      </dl>
    </div>
  );
}

function QuadrantsBody({ block }: { readonly block: HlPositionsBlock }) {
  const { quadrants } = block;
  return (
    <div className="cstack">
      <EvidenceLine kind="measured">按 HL 标记价重算每一户的浮盈亏</EvidenceLine>
      {quadrants === null ? (
        <WhyMissing>{mapMissingReason(block.coverage)}</WhyMissing>
      ) : (
        <>
          <p className="quad__net">
            整体浮盈亏 <Pct value={block.net_upnl_pct} />
            <span className="tone-na">（浮盈亏合计 ÷ 名义额合计）</span>
          </p>
          <SegmentBar
            segments={quadrants.map((q) => ({ key: q.id, pct: q.share_pct ?? 0 }))}
            label={quadrants.map((q) => `${QUADRANT_TEXT[q.id]} ${shareText(q)}`).join("，")}
          />
          <div className="quad">
            {quadrants.map((quadrant) => (
              <QuadrantTile key={quadrant.id} quadrant={quadrant} />
            ))}
          </div>
        </>
      )}
    </div>
  );
}

/** HL 盈亏四象限：多 / 空 × 浮盈 / 浮亏各有多少仓位。订阅 hl_positions 块。 */
export function HlQuadrantsCard() {
  return (
    <BlockPanel
      name="hl_positions"
      card="hlPositions"
      title="HL 盈亏四象限 · 实测"
      className="panel--chain"
      note={(block) =>
        `浮盈亏 = 仓位 ×（标记价 − 整仓均价），不含资金费与手续费；只统计被追踪且没有过期的仓位，规则 ${block.rule_version}。`
      }
    >
      {(block) => <QuadrantsBody block={block} />}
    </BlockPanel>
  );
}
