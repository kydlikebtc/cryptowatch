import { useNow } from "../../../app/hooks.ts";
import { InfoTip } from "../../../components/InfoTip.tsx";
import { APP_CONFIG } from "../../../config.ts";
import type { CexPositionsBlock, VenueBatches, VenueLots } from "../../../contract/index.ts";
import { fmtPct } from "../../../lib/format.ts";
import { fmtBtc, fmtHours } from "../../../lib/formatMarket.ts";
import { BlockPanel } from "../../terminal/BlockPanel.tsx";
import { venueName } from "../../terminal/venues.ts";
import { EvidenceLine } from "../shared/Evidence.tsx";
import { venueDisabledReason, venueStaleReason } from "../text.ts";
import { BatchItemView } from "./BatchItemView.tsx";
import { venueEmptyText } from "./cexModel.ts";

const VENUE_STATE_TAG: Readonly<Record<VenueBatches["state"], { readonly text: string; readonly cls: string } | null>> = {
  ok: null,
  warming: { text: "积累中", cls: "ptag ptag--snap" },
  disabled: { text: "已停用", cls: "ptag ptag--soon" },
};
const STALE_TAG = { text: "数据断更", cls: "ptag ptag--soon" };

function LotSide(props: { readonly name: string; readonly btc: number; readonly inProfitPct: number | null }) {
  return (
    <span>
      {props.name} <span className="num">{fmtBtc(props.btc)}</span>
      <span className="tone-na">
        （盈利 {fmtPct(props.inProfitPct, { digits: 0, signed: false })}）
      </span>
    </span>
  );
}

const LOTS_HINT =
  "把每个方向明确的增仓小时都记一笔、再按之后的减仓分摊，得到还在场的数量；盈利占比 = 成本中值相对现价处于盈利的数量占比";

/** 在场 lot 汇总：含没有单独列出的小批次。 */
function Lots({ lots }: { readonly lots: VenueLots }) {
  return (
    <p className="cvenue__lots" title={LOTS_HINT}>
      <span className="tone-na">
        <InfoTip text={LOTS_HINT}>近 {fmtHours(lots.window_h)}估算在场 (BTC)</InfoTip>
      </span>
      <LotSide name="多" btc={lots.long_btc} inProfitPct={lots.long_in_profit_pct} />
      <LotSide name="空" btc={lots.short_btc} inProfitPct={lots.short_in_profit_pct} />
    </p>
  );
}

interface VenueProps {
  readonly venue: VenueBatches;
  readonly disabledReason: string | null;
  /** 数据断更的原因；没有断更为 null。 */
  readonly staleReason: string | null;
  readonly nowMs: number;
}

function Venue({ venue, disabledReason, staleReason, nowMs }: VenueProps) {
  const tag = staleReason === null ? VENUE_STATE_TAG[venue.state] : STALE_TAG;
  const empty = venueEmptyText(venue, disabledReason);
  const name = venueName(venue.venue);
  return (
    <div className="cvenue" role="group" aria-label={name}>
      <div className="cvenue__head">
        <h3 className="cvenue__name">{name}</h3>
        {tag === null ? null : <span className={tag.cls}>{tag.text}</span>}
        {venue.baseline_btc === null ? null : (
          <span className="tone-na" title={`基线来自 ${venue.valid_hours} 个有效小时`}>
            单小时增仓 ≥ <span className="num">{fmtBtc(venue.baseline_btc)}</span> BTC 才算显著
          </span>
        )}
      </div>
      {venue.lots === null ? null : <Lots lots={venue.lots} />}
      {staleReason === null ? null : (
        <p className="cvenue__lots tone-na">{staleReason}；在场汇总先不给，下面的批次是断更之前识别的</p>
      )}
      {empty === null ? (
        <ul className="cbatches" aria-label={`${name}估算批次`}>
          {venue.items.map((item) => (
            <BatchItemView key={item.id} item={item} nowMs={nowMs} />
          ))}
        </ul>
      ) : (
        <p className="cvenue__empty">{empty}</p>
      )}
    </div>
  );
}

function BatchesBody({ block }: { readonly block: CexPositionsBlock }) {
  const nowMs = useNow(APP_CONFIG.health.tickMs);
  return (
    <div className="cstack">
      <EvidenceLine kind="estimate">
        由公开的 OI 变化与主动买卖量推算「哪个小时集中进了一批仓位」，不是逐户持仓
      </EvidenceLine>
      <div className="cvenues">
        {block.batches.map((venue) => (
          <Venue
            key={venue.venue}
            venue={venue}
            disabledReason={venueDisabledReason(block.unavailable, venue.venue)}
            staleReason={venueStaleReason(block.unavailable, venue.venue)}
            nowMs={nowMs}
          />
        ))}
      </div>
    </div>
  );
}

/** CEX 估算批次：按交易所列出 1 小时级别的集中增仓。订阅 cex_positions 块。 */
export function CexBatchesCard() {
  return (
    <BlockPanel
      name="cex_positions"
      card="cexBatches"
      title="CEX 估算批次"
      className="panel--est"
      note={(block) =>
        `规模是小时内开平对冲之后的 OI 净增量，所以写「不少于」；方向指主动成交的一方，不代表谁在持有。成本区、留存、状态与置信度均为估算；减仓的小时缺主动买卖量时分不清平的是哪一边，按各批次剩余量摊到多空两侧，留存标「按 OI 净变化」；涨跌与主动买卖量对不上的减仓小时不冲减，留存可能偏高。每所只单独列出规模最大的几个。门槛为自定基线（${block.rule_version}），每小时收盘后更新一次。`
      }
    >
      {(block) => <BatchesBody block={block} />}
    </BlockPanel>
  );
}
