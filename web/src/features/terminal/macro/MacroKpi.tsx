import { useNow } from "../../../app/hooks.ts";
import { Num } from "../../../components/Num.tsx";
import { APP_CONFIG } from "../../../config.ts";
import { fmtDateTime } from "../../../lib/format.ts";
import { useBlockView } from "../blockMeta.ts";
import { KpiCell } from "../KpiCell.tsx";
import { EventTags } from "./EventTags.tsx";
import { MACRO_TIME_ZONE, fmtCountdown, nextBigEvents } from "./macroModel.ts";

const HOUR = 3_600_000;

/** KPI 条的宏观倒计时：只在接下来 24 小时内有高重要度事件时出现，事件一到就消失。 */
export function MacroKpi() {
  const { payload } = useBlockView("macro");
  const nowMs = useNow(APP_CONFIG.health.tickMs);
  const { kpiWindowMs } = APP_CONFIG.terminal.macro;
  const events = nextBigEvents(payload?.events ?? [], nowMs, kpiWindowMs);
  const [next] = events;
  if (next === undefined) return null;
  const windowText = `${kpiWindowMs / HOUR} 小时内`;
  return (
    <KpiCell
      label="宏观倒计时"
      title={`${windowText}要公布的高重要度事件，来源 ${next.source}；公布前后价格容易剧烈波动`}
      tag={
        <span className="fresh">
          <EventTags event={next} />
        </span>
      }
      value={fmtCountdown(next.ts_ms - nowMs)}
      sub={
        <>
          <span>{next.title}</span>
          <span>
            <Num>{fmtDateTime(next.ts_ms, MACRO_TIME_ZONE)}</Num> 北京时间
          </span>
          {events.length > 1 ? (
            <span>
              {windowText}还有 {events.length - 1} 个
            </span>
          ) : null}
        </>
      }
    />
  );
}
