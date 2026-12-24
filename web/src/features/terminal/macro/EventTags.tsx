import type { MacroEvent } from "../../../contract/index.ts";

/** 事件日期有多可信：官方还没定、或没有在线核对过的都要标出来。 */
export function EventTags({ event }: { readonly event: MacroEvent }) {
  return (
    <>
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
    </>
  );
}
