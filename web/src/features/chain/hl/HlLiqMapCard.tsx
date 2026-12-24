import { Pct } from "../../../components/Num.tsx";
import type { HlPositionsBlock, LiqMap, PositionSide } from "../../../contract/index.ts";
import { fmtInt, fmtUsdM } from "../../../lib/format.ts";
import { distPct, fmtLevel } from "../../../lib/formatMarket.ts";
import { BlockPanel } from "../../terminal/BlockPanel.tsx";
import { CHAIN_CONFIG } from "../chainConfig.ts";
import { EvidenceLine, WhyMissing } from "../shared/Evidence.tsx";
import { SideTag } from "../shared/SideTag.tsx";
import { binUsdM, mapMissingReason, topBins } from "./hlModel.ts";
import { LiqMapChartView } from "./LiqMapChartView.tsx";
import { MagnetReading } from "./MagnetReading.tsx";

interface TopLevelsProps {
  readonly map: LiqMap;
  readonly side: PositionSide;
  readonly price: number | null;
}

const TOP_TITLE: Readonly<Record<PositionSide, string>> = {
  short: "上方空头清算密集位",
  long: "下方多头清算密集位",
};

/** 某一侧最重的几档：图形之外的文字版本。 */
function TopLevels({ map, side, price }: TopLevelsProps) {
  const bins = topBins(map.bins, side, CHAIN_CONFIG.liqMap.topPerSide);
  return (
    <div className="lmap__top">
      <h3 className="lmap__toptitle">
        <SideTag side={side} /> {TOP_TITLE[side]}
      </h3>
      {bins.length === 0 ? (
        <p className="tone-na">这一侧没有达到门槛的仓位</p>
      ) : (
        <table className="lvls" aria-label={TOP_TITLE[side]}>
          <thead>
            <tr>
              <th scope="col">价位档</th>
              <th scope="col">距标记价</th>
              <th scope="col">待清算</th>
              <th scope="col">户数</th>
            </tr>
          </thead>
          <tbody>
            {bins.map((bin) => (
              <tr key={bin.px}>
                <th scope="row" className="num">
                  {fmtLevel(bin.px)} – {fmtLevel(bin.px + map.bin_usd)}
                </th>
                <td>
                  <Pct value={distPct(bin.px + map.bin_usd / 2, price)} digits={1} plain />
                </td>
                <td className="num">{fmtUsdM(binUsdM(bin, side))}</td>
                <td className="num">{fmtInt(bin.n)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}

function LiqMapBody({ block }: { readonly block: HlPositionsBlock }) {
  const map = block.liq_map;
  return (
    <div className="cstack">
      <EvidenceLine kind="measured">交易所按户给出的强平价，只含被追踪的地址</EvidenceLine>
      {map === null ? (
        <WhyMissing>{mapMissingReason(block.coverage)}</WhyMissing>
      ) : (
        <>
          <MagnetReading magnet={map.magnet} coverage={block.coverage} />
          <div className="lmap__cols">
            <LiqMapChartView map={map} price={block.price} />
            <div className="lmap__tops">
              <TopLevels map={map} side="short" price={block.price} />
              <TopLevels map={map} side="long" price={block.price} />
            </div>
          </div>
        </>
      )}
    </div>
  );
}

function liqMapNote(block: HlPositionsBlock): string {
  const map = block.liq_map;
  const scope =
    map === null
      ? ""
      : `每档 $${map.bin_usd}，只计名义额不小于 ${fmtUsdM(map.min_pos_usd / 1_000_000)} 且有强平价的仓位，画到标记价 ±${map.range_pct}%；`;
  return `现价用 Hyperliquid 标记价，不是币安现价。${scope}全仓仓位的强平价会随账户里其他仓位变动。磁力为自定基线（${block.rule_version}），只比较两侧待清算额的轻重，不预测方向。`;
}

/** HL 清算地图：按价位的待清算名义额、两侧密集位与清算磁力。订阅 hl_positions 块。 */
export function HlLiqMapCard() {
  return (
    <BlockPanel
      name="hl_positions"
      card="hlPositions"
      title="HL 清算地图 · 实测"
      className="panel--chain"
      note={liqMapNote}
    >
      {(block) => <LiqMapBody block={block} />}
    </BlockPanel>
  );
}
