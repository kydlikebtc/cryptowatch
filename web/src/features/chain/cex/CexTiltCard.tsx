import type { CexPositionsBlock, CexTilt, CexVenue, UnavailableItem } from "../../../contract/index.ts";
import { CEX_VENUES } from "../../../contract/index.ts";
import { fmtSigned } from "../../../lib/formatMarket.ts";
import { BlockPanel } from "../../terminal/BlockPanel.tsx";
import { DirMark } from "../../terminal/DirMark.tsx";
import { EvidenceLine } from "../shared/Evidence.tsx";
import { ScrollHint } from "../shared/ScrollHint.tsx";
import { UnavailableList } from "../shared/UnavailableList.tsx";
import { venueDisabledReason } from "../text.ts";
import { consensusText } from "./cexModel.ts";
import { DerivedTable, TiltTable } from "./TiltTables.tsx";

function Consensus({ consensus }: { readonly consensus: CexTilt["consensus"] }) {
  const text = consensusText(consensus.label);
  const z = (value: number | null): string => (value === null ? "缺" : fmtSigned(value, 2));
  return (
    <div className="ctilt__cons" data-testid="tilt-consensus">
      <span className="tone-na">跨所共识</span>
      {text.dir === null ? null : <DirMark dir={text.dir} />}
      <strong>{text.label}</strong>
      <span className="tone-na">
        {text.hint}；z 值 币安 <span className="num">{z(consensus.z_binance)}</span> / OKX{" "}
        <span className="num">{z(consensus.z_okx)}</span>，门槛 ±<span className="num">{consensus.z_min}</span>
      </span>
    </div>
  );
}

function disabledVenues(items: readonly UnavailableItem[]): ReadonlySet<CexVenue> {
  return new Set(CEX_VENUES.filter((venue) => venueDisabledReason(items, venue) !== null));
}

function TiltBody({ block }: { readonly block: CexPositionsBlock }) {
  const { tilt, unavailable } = block;
  return (
    <>
      <div className="cpad cstack">
        <EvidenceLine kind="ratio">交易所公布的多空比例，不是逐户实测；群体里含做市与期现套利盘</EvidenceLine>
        <Consensus consensus={tilt.consensus} />
        <ScrollHint />
      </div>
      <TiltTable tilt={tilt} disabled={disabledVenues(unavailable)} asOfMs={block.as_of_ms} />
      <div className="cpad cstack">
        <DerivedTable rows={tilt.derived} />
        <ul className="cnotes" aria-label="口径说明">
          {tilt.notes.map((note) => (
            <li key={note}>{note}</li>
          ))}
        </ul>
        <UnavailableList items={unavailable} />
      </div>
    </>
  );
}

/** 大户倾向：三所公开的多头占比、派生指标与跨所共识。订阅 cex_positions 块。 */
export function CexTiltCard() {
  return (
    <BlockPanel
      name="cex_positions"
      card="cexTilt"
      title="大户倾向 · 比例"
      className="panel--flush panel--est"
      note={(block) =>
        `各所「大户」的定义不同，原始占比不能互相比较；共识比的是各自持仓量口径相对自己历史的 z 值。基线窗口与门槛为自定基线（${block.rule_version}）。`
      }
    >
      {(block) => <TiltBody block={block} />}
    </BlockPanel>
  );
}
