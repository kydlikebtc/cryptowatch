import { useState } from "react";

import { HintTh } from "../../../components/HintTh.tsx";
import type { CostBand, HlPositionsBlock } from "../../../contract/index.ts";
import { fmtInt, fmtPct, fmtUsdM } from "../../../lib/format.ts";
import { fmtLevel } from "../../../lib/formatMarket.ts";
import { BlockPanel } from "../../terminal/BlockPanel.tsx";
import { CHAIN_CONFIG } from "../chainConfig.ts";
import { DivergingBar } from "../shared/Bars.tsx";
import { EvidenceLine, WhyMissing } from "../shared/Evidence.tsx";
import { MoreButton } from "../shared/MoreButton.tsx";
import { ScrollHint } from "../shared/ScrollHint.tsx";
import { bandDominantSide, mapMissingReason, nearestBands } from "./hlModel.ts";

const HEADERS: readonly (readonly [string, "left" | "right", string?])[] = [
  ["价位带", "left"],
  ["状态", "left"],
  ["多头", "right"],
  ["空头", "right"],
  ["多 ← → 空", "left", "中线向左为多头、向右为空头，全部价位带共用一个刻度"],
  ["户数", "right"],
  ["原班剩仓", "right", "第一次看到时就在这条带的那批地址，现在还剩多少仓位；户数太少不给"],
];
const COLUMN_COUNT = HEADERS.length;

function rangeText(band: CostBand): string {
  return `${fmtLevel(band.lo)} – ${fmtLevel(band.hi)}`;
}

/** 现价所在带的补充行：近 1 小时在这条带里加了多少、减了多少；这一小时没有一直看着就写明暂缺。 */
function FlowRow({ band }: { readonly band: CostBand }) {
  const isUnknown = band.add_1h_usd_m === null && band.sub_1h_usd_m === null;
  return (
    <tr className="cband__flow">
      <td className="tbl__td tbl__td--left" colSpan={COLUMN_COUNT} data-testid="band-flow">
        {isUnknown ? (
          "近 1 小时在现价带内的加减仓暂缺：这一小时里有一段没有持续观测（刚启动、休眠或断线）"
        ) : (
          <>
            近 1 小时在现价带内：加仓 <span className="num">{fmtUsdM(band.add_1h_usd_m)}</span> · 减仓{" "}
            <span className="num">{fmtUsdM(band.sub_1h_usd_m)}</span>
          </>
        )}
      </td>
    </tr>
  );
}

function BandRow({ band, max }: { readonly band: CostBand; readonly max: number }) {
  const side = bandDominantSide(band);
  const label = `多头 ${fmtUsdM(band.long_usd_m)}，空头 ${fmtUsdM(band.short_usd_m)}`;
  const here = band.state_code === "at_price";
  return (
    <tr className={here ? "tbl__row cband__row is-price" : "tbl__row cband__row"} data-testid="cost-band">
      <th scope="row" className="tbl__td tbl__td--left tbl__sticky num">
        {rangeText(band)}
      </th>
      <td className="tbl__td tbl__td--left">
        <span className={`cband__state cband__state--${side ?? "none"}`}>{band.state_label}</span>
      </td>
      <td className="tbl__td tbl__td--right num">{fmtUsdM(band.long_usd_m)}</td>
      <td className="tbl__td tbl__td--right num">{fmtUsdM(band.short_usd_m)}</td>
      <td className="tbl__td tbl__td--left cband__bar">
        <DivergingBar long={band.long_usd_m} short={band.short_usd_m} max={max} label={label} />
      </td>
      <td className="tbl__td tbl__td--right num">{fmtInt(band.n)}</td>
      <td className="tbl__td tbl__td--right">
        {band.cohort_remain_pct === null ? (
          <span className="tone-na">样本不足</span>
        ) : (
          <span className="num">{fmtPct(band.cohort_remain_pct, { digits: 1, signed: false })}</span>
        )}
      </td>
    </tr>
  );
}

function BandTable({ bands, max }: { readonly bands: readonly CostBand[]; readonly max: number }) {
  return (
    <div className="tblwrap">
      <table className="tbl tbl--compact">
        <thead>
          <tr>
            {HEADERS.map(([label, align, title], index) => (
              <HintTh
                key={label}
                scope="col"
                hint={title}
                className={`tbl__th tbl__th--${align}${index === 0 ? " tbl__sticky" : ""}`}
              >
                {label}
              </HintTh>
            ))}
          </tr>
        </thead>
        <tbody>
          {bands.flatMap((band) => [
            <BandRow key={band.lo} band={band} max={max} />,
            ...(band.state_code === "at_price" ? [<FlowRow key={`${band.lo}-flow`} band={band} />] : []),
          ])}
        </tbody>
      </table>
    </div>
  );
}

function CostBandsBody({ block }: { readonly block: HlPositionsBlock }) {
  const [expanded, setExpanded] = useState(false);
  const all = block.cost_bands;
  const collapsed = CHAIN_CONFIG.collapsed.costBands;
  return (
    <>
      <div className="cpad">
        <EvidenceLine kind="measured">按整仓均价把被追踪的仓位归到 $1,000 一档的价位带</EvidenceLine>
      </div>
      {all === null ? (
        <div className="cpad">
          <WhyMissing>{mapMissingReason(block.coverage)}</WhyMissing>
        </div>
      ) : all.length === 0 ? (
        <p className="cpad tone-na">现价附近没有被追踪的仓位</p>
      ) : (
        <>
          <div className="cpad cpad--hint">
            <ScrollHint />
          </div>
          <BandTable
            bands={expanded ? all : nearestBands(all, block.price, collapsed)}
            max={Math.max(...all.flatMap((band) => [band.long_usd_m, band.short_usd_m]))}
          />
          <div className="cpad">
            <MoreButton
              total={all.length}
              collapsed={collapsed}
              expanded={expanded}
              unit="条价位带"
              onToggle={() => {
                setExpanded(!expanded);
              }}
            />
          </div>
        </>
      )}
    </>
  );
}

/** HL 成本带：开仓均价按价位分布，配状态、原班剩仓与现价带的近 1 小时加减仓。订阅 hl_positions 块。 */
export function HlCostBandsCard() {
  return (
    <BlockPanel
      name="hl_positions"
      card="hlPositions"
      title="HL 成本带 · 实测"
      className="panel--flush panel--chain"
      note={(block) =>
        `仓位是实测，状态名称是按多空占优与现价相对位置归类的自定基线（${block.rule_version}）。加减仓只统计现价所在带；只列现价附近、有仓位的价位带。`
      }
    >
      {(block) => <CostBandsBody block={block} />}
    </BlockPanel>
  );
}
