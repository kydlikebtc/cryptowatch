import { useRef, useState } from "react";

import { useLivePrice } from "../../../app/hooks.ts";
import { Pct } from "../../../components/Num.tsx";
import type { Booster, WaveInfo, WavePhase, WaveRange } from "../../../contract/index.ts";
import { fmtLevel } from "../../../lib/formatMarket.ts";
import { BlockPanel } from "../BlockPanel.tsx";
import { DirMark } from "../DirMark.tsx";
import { dirText } from "../dir.ts";
import { BreakoutInfo } from "../range/BreakoutInfo.tsx";
import { usablePrice } from "../range/rangeModel.ts";
import { WaveHistoryDrawer } from "./WaveHistoryDrawer.tsx";
import { boosterValue, phaseDurationText, phaseLamps, waveLevels } from "./waveModel.ts";

/** 六盏阶段灯：当前阶段点亮并标 aria-current。 */
function Lamps({ wave }: { readonly wave: WavePhase }) {
  return (
    <ol className="lamps" aria-label="波段阶段">
      {phaseLamps(wave).map((lamp) => (
        <li
          key={lamp.code}
          className={`lamp lamp--${lamp.code}${lamp.current ? " is-on" : ""}`}
          {...(lamp.current ? { "aria-current": "step" as const } : {})}
        >
          <span className="lamp__no num">{lamp.no}</span>
          <span className="lamp__label">{lamp.label}</span>
        </li>
      ))}
    </ol>
  );
}

function Now({ info }: { readonly info: WaveInfo }) {
  const duration = phaseDurationText(info.phase_duration);
  const failed = info.wave.phase_code === "failed" && info.wave.dir !== 0;
  return (
    <div className="wave__now" data-testid="wave-now">
      <strong className={`wave__phase wave__phase--${info.wave.phase_code ?? "idle"}`}>
        {/* 破位失败时把破位方向并进名字：单放一个「▼ 向下」容易被读成现在偏空，其实是向下破位没成 */}
        {failed ? `${dirText(info.wave.dir, "move")}${info.wave.phase_label}` : info.wave.phase_label}
      </strong>
      {failed ? null : <DirMark dir={info.wave.dir} wording="move" />}
      {duration === null ? null : <span className="wave__dur">{duration}</span>}
      {info.wave.tip === "" ? null : <p className="wave__tip">{info.wave.tip}</p>}
    </div>
  );
}

function Levels({ range, price }: { readonly range: WaveRange; readonly price: number | null }) {
  return (
    <table className="lvls" aria-label="波段依据的价位">
      <thead>
        <tr>
          <th scope="col">4H 箱体价位</th>
          <th scope="col">价格</th>
          <th scope="col">距现价</th>
        </tr>
      </thead>
      <tbody>
        {waveLevels(range, price).map((level) => (
          <tr key={level.key} className={`lvls__row lvls__row--${level.key}`}>
            <th scope="row">{level.label}</th>
            <td className="num">{fmtLevel(level.price)}</td>
            <td>
              <Pct value={level.distPct} />
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

/** 等待新箱体时服务端仍带着最近结束的那个箱体：只交代它已结束，不再列早已被越过的确认位。 */
function EndedBox({ range }: { readonly range: WaveRange }) {
  return (
    <p className="tone-na" data-testid="wave-prev-box">
      前一个 4H 箱体{" "}
      <span className="num">
        {fmtLevel(range.lo)} – {fmtLevel(range.hi)}
      </span>{" "}
      已结束，价位待新箱体成立后给出
    </p>
  );
}

function Basis({ info, price }: { readonly info: WaveInfo; readonly price: number | null }) {
  if (info.range === null) return <p className="tone-na">暂无可依据的 4H 箱体，价位待新箱体成立后给出</p>;
  if (info.wave.phase_code === null) return <EndedBox range={info.range} />;
  return <Levels range={info.range} price={price} />;
}

function BoosterItem({ booster }: { readonly booster: Booster }) {
  return (
    <li className={booster.available ? "boost" : "boost boost--off"}>
      <span className="boost__label">{booster.label}</span>
      {booster.available ? (
        <span className="boost__value num">{boosterValue(booster)}</span>
      ) : (
        <span className="ptag ptag--soon">不可用</span>
      )}
      <span className="boost__reading">{booster.reading}</span>
    </li>
  );
}

function Boosters({ boosters }: { readonly boosters: readonly Booster[] }) {
  return (
    <div className="wave__boost">
      <div className="wave__subtitle">助推因子</div>
      <ul className="boosts" aria-label="助推因子">
        {boosters.map((booster) => (
          <BoosterItem key={booster.id} booster={booster} />
        ))}
      </ul>
    </div>
  );
}

function WaveBody({ info, ruleVersion }: { readonly info: WaveInfo; readonly ruleVersion: string }) {
  const price = usablePrice(useLivePrice());
  const [open, setOpen] = useState(false);
  const openRef = useRef<HTMLButtonElement>(null);
  const segments = info.history.length;
  const close = (): void => {
    setOpen(false);
    openRef.current?.focus();
  };
  return (
    <div className="wave">
      <Lamps wave={info.wave} />
      <Now info={info} />
      <Basis info={info} price={price} />
      {info.breakout === null ? null : <BreakoutInfo breakout={info.breakout} frame="4H" price={price} />}
      <Boosters boosters={info.boosters} />
      <button
        ref={openRef}
        type="button"
        className="btn btn--mini wave__history"
        disabled={segments === 0}
        aria-haspopup="dialog"
        onClick={() => {
          setOpen(true);
        }}
      >
        {segments === 0 ? "波段历程（暂无）" : `波段历程（${segments} 段）`}
      </button>
      {open ? <WaveHistoryDrawer history={info.history} ruleVersion={ruleVersion} onClose={close} /> : null}
    </div>
  );
}

/** 波段状态卡：六阶段指示、方向、破位信息、助推因子与「波段历程」抽屉。订阅 range 块。 */
export function WaveCard() {
  return (
    <BlockPanel
      name="range"
      card="wave"
      title="波段状态"
      className="panel--wave"
      note={(block) =>
        `阶段判定、操作提示与助推因子为自定基线（${block.rule_version}），依据 4H 箱体与已收盘 K 线；助推因子只作参考，不参与阶段判定。第 5 阶段在 TP1 命中或破位满 24 小时（窗口结束）时进入，两种情况都算。距现价只在实时价未延迟时显示。`
      }
    >
      {(block) => <WaveBody info={block.wave} ruleVersion={block.rule_version} />}
    </BlockPanel>
  );
}
