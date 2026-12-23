import { useNow } from "../../../app/hooks.ts";
import { APP_CONFIG } from "../../../config.ts";
import type { MacroEvent } from "../../../contract/index.ts";
import { fmtDateTime } from "../../../lib/format.ts";
import { fmtCountdown, upcomingEvents } from "./macroModel.ts";

/** 卡片上最多列几个事件。 */
const SHOWN_EVENTS = 3;
const TIME_ZONE = "Asia/Shanghai";

function EventRow({ event, nowMs }: { readonly event: MacroEvent; readonly nowMs: number }) {
  return (
    <li className="macrocal__row">
      <span className="macrocal__name">
        {event.title}
        {event.tentative ? (
          <span className="ptag ptag--soon" title="官方尚未确认的暂定日期">
            暂定
          </span>
        ) : null}
        {event.verified ? null : (
          <span className="ptag ptag--delayed" title="来自内置日程表，没有在线核对过官方日程">
            未校验
          </span>
        )}
      </span>
      <span className="macrocal__when num">
        <span>{fmtDateTime(event.ts_ms, TIME_ZONE)} 北京时间</span> <span>{fmtCountdown(event.ts_ms - nowMs)}后</span>
      </span>
    </li>
  );
}

/** 经济日历：下一事件的倒计时与最近几个事件。时间一律用北京时间，倒计时按本机时刻实时算。 */
export function MacroCalendar({ events }: { readonly events: readonly MacroEvent[] }) {
  const nowMs = useNow(APP_CONFIG.health.tickMs);
  const upcoming = upcomingEvents(events, nowMs, SHOWN_EVENTS);
  const next = upcoming[0];
  if (next === undefined) {
    return (
      <>
        <div className="macro__value tone-na">—</div>
        <div className="macro__sub">
          {events.length === 0 ? "日程还没有下发" : "所列事件都已过去，等待下一次更新"}
        </div>
      </>
    );
  }
  return (
    <>
      <div className="macro__value num">{fmtCountdown(next.ts_ms - nowMs)}</div>
      <ol className="macrocal" aria-label="接下来的宏观事件（北京时间）">
        {upcoming.map((event) => (
          <EventRow key={event.id} event={event} nowMs={nowMs} />
        ))}
      </ol>
    </>
  );
}
