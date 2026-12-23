import { Pct } from "../../../components/Num.tsx";
import type { LiqBand, LiqProfile } from "../../../contract/index.ts";
import { fmtLevel } from "../../../lib/formatMarket.ts";
import { MeterBar } from "../shared/Bars.tsx";
import { SideTag } from "../shared/SideTag.tsx";
import { SIDE_TEXT } from "../text.ts";
import {
  PROFILE_TEXT,
  STRENGTH_TEXT,
  bandAmountText,
  bandDistancePct,
  bandsBySide,
  leverageText,
  profileGap,
  windowText,
} from "./liqEstModel.ts";

interface BandProps {
  readonly band: LiqBand;
  readonly price: number | null;
  readonly calibrated: boolean;
}

function Band({ band, price, calibrated }: BandProps) {
  const amount = bandAmountText(band, calibrated);
  const range = `${fmtLevel(band.px_lo)} – ${fmtLevel(band.px_hi)}`;
  return (
    <li className="eband" data-testid="liq-band">
      <SideTag side={band.side} />
      <span className="num eband__px">{range}</span>
      <span className="eband__dist" title="到靠近现价那一沿的距离">
        <Pct value={bandDistancePct(band, price)} digits={1} plain />
      </span>
      <MeterBar
        pct={band.rel}
        label={`${SIDE_TEXT[band.side]}估算带 ${range}，相对强度 ${band.rel.toFixed(0)}`}
        tone={band.side}
        hatched
      />
      <span className="num eband__rel">{band.rel.toFixed(0)}</span>
      <span className="eband__tags">
        <span className={band.strength === "high" ? "ptag eband__high" : "ptag"}>{STRENGTH_TEXT[band.strength]}</span>
        {band.resonance ? (
          <span className="ptag ptag--hot" title="短线与大级别两档参数在同一价位都很强">
            两档共振
          </span>
        ) : null}
        {amount === null ? null : <span className="num">{amount}</span>}
      </span>
    </li>
  );
}

function BandSide(props: { readonly bands: readonly LiqBand[]; readonly empty: string } & Omit<BandProps, "band">) {
  const { bands, empty, price, calibrated } = props;
  if (bands.length === 0) return <p className="eband__none tone-na">{empty}</p>;
  return (
    <ol className="ebands">
      {bands.map((band) => (
        <Band key={`${band.side}:${band.px_lo}`} band={band} price={price} calibrated={calibrated} />
      ))}
    </ol>
  );
}

export interface ProfileViewProps {
  readonly profile: LiqProfile;
  readonly price: number | null;
  readonly calibrated: boolean;
}

function Bands({ profile, price, calibrated }: ProfileViewProps) {
  const { above, below } = bandsBySide(profile.bands);
  return (
    <>
      <BandSide bands={above} empty="上方没有明显的空头估算带" price={price} calibrated={calibrated} />
      <p className="eprof__price">
        现价 <span className="num">{fmtLevel(price)}</span>
      </p>
      <BandSide bands={below} empty="下方没有明显的多头估算带" price={price} calibrated={calibrated} />
    </>
  );
}

/** 一档参数的估算带：按价位降序，空头带在现价上方、多头带在下方，中间隔一条现价线。 */
export function ProfileView({ profile, price, calibrated }: ProfileViewProps) {
  const name = PROFILE_TEXT[profile.id];
  const gap = profileGap(profile, price);
  return (
    <div className="eprof" role="group" aria-label={name}>
      <div className="eprof__head">
        <h3 className="eprof__name">{name}</h3>
        <span className="tone-na">
          近 {windowText(profile.window_h)}的增仓 · 半衰期 {windowText(profile.half_life_h)}
        </span>
      </div>
      <p className="eprof__lev" title="模型假设的杠杆分布，不是观测到的">
        假设杠杆 <span className="num">{leverageText(profile.leverage)}</span>
      </p>
      {gap === null ? <Bands profile={profile} price={price} calibrated={calibrated} /> : <p className="eband__none tone-na">{gap}</p>}
    </div>
  );
}
