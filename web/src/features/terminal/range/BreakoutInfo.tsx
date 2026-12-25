import type { ReactNode } from "react";

import { Pct } from "../../../components/Num.tsx";
import type { Breakout, PrevRange } from "../../../contract/index.ts";
import { fmtDateTime, fmtRatio } from "../../../lib/format.ts";
import { ACCUMULATING, distPct, fmtLevel } from "../../../lib/formatMarket.ts";
import { dirText } from "../dir.ts";
import { DirMark } from "../DirMark.tsx";
import { VOL_TAG_TEXT, fmtBoxHours } from "./rangeModel.ts";

function Row({ label, children }: { readonly label: string; readonly children: ReactNode }) {
  return (
    <div className="brk__row">
      <dt>{label}</dt>
      <dd>{children}</dd>
    </div>
  );
}

/** 破位那根 K 线的量能；30 日基线还不够时没有倍数。 */
function Volume({ breakout }: { readonly breakout: Breakout }) {
  if (breakout.vol_rel === null) {
    return (
      <span className="tone-na" title="同周期 30 日均量的基线还不够">
        {ACCUMULATING}
      </span>
    );
  }
  return (
    <>
      <span className="num">{fmtRatio(breakout.vol_rel)}</span> × 均量
      {breakout.vol_tag === null ? "" : ` · ${VOL_TAG_TEXT[breakout.vol_tag]}`}
    </>
  );
}

interface TargetProps {
  readonly px: number;
  readonly hit: boolean;
  readonly price: number | null;
  /** 「未到」的补充说明；没有不写。 */
  readonly note?: string | null;
}

function Target({ px, hit, price, note = null }: TargetProps) {
  return (
    <>
      <span className="num">{fmtLevel(px)}</span>
      <Pct value={distPct(px, price)} />
      <span className={hit ? "brk__hit brk__hit--yes" : "brk__hit"}>
        {hit ? "已到" : `未到${note === null ? "" : `（${note}）`}`}
      </span>
    </>
  );
}

/**
 * 结构规则可以只从破位的下一根 K 线起数目标命中，而最大延伸始终含破位那根；两个读数看着对不上时说明原因。
 */
function tp1Note({ tp1_hit: hit, tp1_on_break_bar: onBreakBar }: Breakout): string | null {
  return onBreakBar === true && !hit ? "破位那根越过，未计入" : null;
}

function StatusTag({ breakout }: { readonly breakout: Breakout }) {
  if (breakout.failed) {
    return (
      <span className="ptag ptag--bad" title="破位后有 K 线收盘回到箱内">
        破位失败
      </span>
    );
  }
  if (breakout.in_golden_window) {
    return (
      <span className="ptag ptag--hot" title="窗口的起止由结构规则定义">
        黄金窗口内
      </span>
    );
  }
  return (
    <span className="ptag" title="窗口的起止由结构规则定义">
      不在黄金窗口
    </span>
  );
}

function tone(breakout: Breakout): string {
  if (breakout.failed) return "failed";
  return breakout.dir === 1 ? "up" : "down";
}

export interface BreakoutInfoProps {
  readonly breakout: Breakout;
  /** 周期名（4H / 1H），用在分组标题里。 */
  readonly frame: string;
  /** 实时价，用来算目标位距现价；没有为 null。 */
  readonly price: number | null;
  /** 给出时表示新箱体已经成立、这是仍在跟踪的前一次破位：标题加「前次」，并写出它破的是哪个箱体。 */
  readonly priorBox?: PrevRange | null;
}

/** 一次破位及其后续跟踪：确认位、量能、两个目标位、最大延伸、黄金窗口 / 失败。 */
export function BreakoutInfo({ breakout, frame, price, priorBox = null }: BreakoutInfoProps) {
  const which = priorBox === null ? "" : "前次";
  return (
    <div className={`brk brk--${tone(breakout)}`} role="group" aria-label={`${frame} ${which}破位跟踪`}>
      <div className="brk__head">
        <strong className="brk__title">
          <DirMark dir={breakout.dir} /> {which}
          {dirText(breakout.dir, "move")}破位
        </strong>
        <StatusTag breakout={breakout} />
        <span className="brk__when">
          <span className="num">{fmtDateTime(breakout.brk_ms)}</span> 确认 · {fmtBoxHours(breakout.age_h)}前
        </span>
      </div>
      <dl className="brk__kv">
        {priorBox === null ? null : (
          <Row label="原箱体">
            <span className="num">
              {fmtLevel(priorBox.low)} – {fmtLevel(priorBox.high)}
            </span>
          </Row>
        )}
        <Row label="确认位">
          <span className="num">{fmtLevel(breakout.brk_px)}</span>
        </Row>
        <Row label="量能">
          <Volume breakout={breakout} />
        </Row>
        <Row label="TP1">
          <Target px={breakout.tp1} hit={breakout.tp1_hit} price={price} note={tp1Note(breakout)} />
        </Row>
        <Row label="TP2">
          <Target px={breakout.tp2} hit={breakout.tp2_hit} price={price} />
        </Row>
        <Row label="最大延伸">
          <span className="num">{fmtRatio(breakout.ext_w)}</span> 倍箱宽
        </Row>
      </dl>
    </div>
  );
}
