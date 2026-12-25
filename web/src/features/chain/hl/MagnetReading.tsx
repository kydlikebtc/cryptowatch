import { InfoTip } from "../../../components/InfoTip.tsx";
import type { HlCoverage, LiqMagnet } from "../../../contract/index.ts";
import { fmtUsdM } from "../../../lib/format.ts";
import { fmtLevel, fmtSigned } from "../../../lib/formatMarket.ts";
import { DirMark } from "../../terminal/DirMark.tsx";
import { SegmentBar } from "../shared/Bars.tsx";
import { WhyMissing } from "../shared/Evidence.tsx";
import { magnetMissingReason } from "./hlModel.ts";
import { MAGNET_DIR, MAGNET_TEXT } from "./magnet.ts";

const BIAS_HINT = "（上方 − 下方）÷（上方 + 下方），−1 到 1";

function MagnetBar({ magnet }: { readonly magnet: LiqMagnet }) {
  const total = magnet.up_w_m + magnet.dn_w_m;
  if (total <= 0) return null;
  const dnPct = (magnet.dn_w_m / total) * 100;
  const label = `下方多头待清算 ${fmtUsdM(magnet.dn_w_m)}，上方空头待清算 ${fmtUsdM(magnet.up_w_m)}`;
  return (
    <SegmentBar
      segments={[
        { key: "long", pct: dnPct },
        { key: "short", pct: 100 - dnPct },
      ]}
      label={label}
    />
  );
}

function MagnetSide(props: { readonly title: string; readonly usdM: number; readonly px: number | null }) {
  return (
    <span className="mag__side">
      {props.title} <strong className="num">{fmtUsdM(props.usdM)}</strong>
      <span className="tone-na">
        最重 <span className="num">{fmtLevel(props.px)}</span>
      </span>
    </span>
  );
}

export interface MagnetReadingProps {
  readonly magnet: LiqMagnet | null;
  readonly coverage: HlCoverage;
}

/** 清算磁力读数：现价上下一定范围内，哪一侧的待清算额更重。 */
export function MagnetReading({ magnet, coverage }: MagnetReadingProps) {
  if (magnet === null) {
    return (
      <div className="mag" data-testid="magnet">
        <span className="mag__label">清算磁力</span>
        <WhyMissing>{magnetMissingReason(coverage).detail}</WhyMissing>
      </div>
    );
  }
  return (
    <div className="mag" data-testid="magnet">
      <div className="mag__head">
        <span className="mag__label">清算磁力</span>
        <DirMark dir={MAGNET_DIR[magnet.label]} />
        <strong>{MAGNET_TEXT[magnet.label]}</strong>
        <span className="num" title={BIAS_HINT}>
          <InfoTip text={BIAS_HINT}>{fmtSigned(magnet.bias, 2)}</InfoTip>
        </span>
        <span className="tone-na">只看标记价 ±{magnet.range_pct}% 以内</span>
      </div>
      <MagnetBar magnet={magnet} />
      <div className="mag__sides">
        <MagnetSide title="下方多头" usdM={magnet.dn_w_m} px={magnet.dn_px} />
        <MagnetSide title="上方空头" usdM={magnet.up_w_m} px={magnet.up_px} />
      </div>
    </div>
  );
}
