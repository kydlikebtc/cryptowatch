import type { ReactNode } from "react";

import { Num } from "../../../components/Num.tsx";
import type { RecentMove, RecentPnl, SmartEvent } from "../../../contract/index.ts";
import { DASH, fmtAge, fmtDateTime, fmtPct, fmtUsdM, toneOf } from "../../../lib/format.ts";
import { fmtBtc, fmtLevel, fmtUsdMSigned } from "../../../lib/formatMarket.ts";
import { DirMark } from "../../terminal/DirMark.tsx";
import { moveDir, moveText } from "../text.ts";
import { TAG_TEXT, eventLiqText, wasSkipped } from "./hlModel.ts";

function Tags({ event }: { readonly event: SmartEvent }) {
  return (
    <>
      {event.tag === null ? (
        <span className="ctag ctag--pending" title="这个地址的成交历史还没回补完，标签未定">
          画像中
        </span>
      ) : (
        <span className={`ctag ctag--${event.tag}`}>{TAG_TEXT[event.tag]}</span>
      )}
      {event.is_whale ? (
        <span className="ctag ctag--whale" title="名义额达到鲸门槛；与标签互相独立">
          鲸
        </span>
      ) : null}
    </>
  );
}

interface FieldProps {
  readonly label: string;
  readonly title?: string;
  /** 内容较长，占两格 */
  readonly wide?: boolean;
  readonly children: ReactNode;
}

function Field({ label, title, wide = false, children }: FieldProps) {
  return (
    <div title={title} className={wide ? "smove__wide" : undefined}>
      <dt>{label}</dt>
      <dd>{children}</dd>
    </div>
  );
}

/** 近 7 天的已平回合；画像没做完时没有。 */
function Week({ d7 }: { readonly d7: RecentPnl | null }) {
  if (d7 === null) return <span className="tone-na">画像中</span>;
  return (
    <>
      <Num tone={toneOf(d7.pnl_usd)}>{fmtUsdMSigned(d7.pnl_usd / 1_000_000)}</Num>
      <span className="tone-na">
        {" "}
        {d7.rounds_n} 回合 · 胜率 {fmtPct(d7.win_rate_pct, { digits: 0, signed: false })}
      </span>
    </>
  );
}

/** 确认轮询回来之前，杠杆与均价还不知道；平仓后本来就没有。 */
function afterConfirm(event: SmartEvent, value: number | null, format: (value: number) => string): string {
  if (value !== null) return format(value);
  if (wasSkipped(event)) return "未查";
  return event.confirmed || event.pos_btc === 0 ? DASH : "待确认";
}

const SKIPPED_HINT = "同一地址连着几笔时只核对最后一笔，这一笔没有单独查";
const DERIVED_HINT = "没有单独查，按成交推算";

function Fields({ event }: { readonly event: SmartEvent }) {
  const skipped = wasSkipped(event);
  const hint = skipped ? { title: SKIPPED_HINT } : {};
  return (
    <dl className="smove__kv">
      <Field label="成交价">
        <span className="num">{fmtLevel(event.price)}</span>
      </Field>
      <Field label="动作后仓位" {...(skipped ? { title: DERIVED_HINT } : {})} wide>
        <span className="num">
          {event.pos_btc === 0 ? "已平完" : `${fmtBtc(event.pos_btc)} BTC / ${fmtUsdM(event.pos_usd_m)}`}
        </span>
      </Field>
      <Field label="杠杆" {...hint}>
        <span className="num">{afterConfirm(event, event.leverage, (v) => `${v}×`)}</span>
      </Field>
      <Field label="整仓均价" {...hint}>
        <span className="num">{afterConfirm(event, event.entry_px, fmtLevel)}</span>
      </Field>
      <Field label="强平价" {...hint}>
        <span className="num">{eventLiqText(event)}</span>
      </Field>
      <Field label="近 7 天" title="近 7 天已平回合的净盈亏（扣手续费），含全部永续标的" wide>
        <Week d7={event.d7} />
      </Field>
    </dl>
  );
}

function Recent({ moves, nowMs }: { readonly moves: readonly RecentMove[]; readonly nowMs: number }) {
  if (moves.length === 0) return <p className="smove__recent tone-na">此前没有记录到动作</p>;
  return (
    <div className="smove__recent">
      <span>此前</span>
      <ol aria-label="此前的动作">
        {moves.map((move) => (
          <li key={`${move.ts_ms}:${move.action}`} title={fmtDateTime(move.ts_ms)}>
            {moveText(move.action, move.side)} <span className="num">{fmtBtc(move.delta_btc)}</span>
            <span className="tone-na"> {fmtAge(nowMs - move.ts_ms)}</span>
          </li>
        ))}
      </ol>
    </div>
  );
}

/** 聪明钱动向流里的一条：谁（截断地址 + 标签）、做了什么、多大、之后的仓位与强平价、此前几次动作。 */
export function SmartMove({ event, nowMs }: { readonly event: SmartEvent; readonly nowMs: number }) {
  return (
    <li className="smove" data-testid="smart-event">
      <div className="smove__head">
        <Tags event={event} />
        <DirMark dir={moveDir(event.action, event.side)} />
        <strong>{moveText(event.action, event.side)}</strong>
        <span className="num">{fmtBtc(event.delta_btc)} BTC</span>
        <span className="num smove__usd">{fmtUsdM(event.delta_usd_m)}</span>
        {event.confirmed ? null : (
          <span className="ptag ptag--soon" title="由成交流推算，还没用仓位查询核对">
            待核对
          </span>
        )}
        <time
          className="smove__time"
          dateTime={new Date(event.ts_ms).toISOString()}
          title={fmtDateTime(event.ts_ms)}
        >
          {fmtAge(nowMs - event.ts_ms)}
        </time>
      </div>
      <Fields event={event} />
      <div className="smove__foot">
        <span className="smove__addr num" title="地址只显示截断形式">
          {event.addr_short}
        </span>
        <Recent moves={event.recent} nowMs={nowMs} />
      </div>
    </li>
  );
}
