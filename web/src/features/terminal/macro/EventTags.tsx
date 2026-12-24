import type { MacroEvent } from "../../../contract/index.ts";

/** 事件日期有多可信：官方还没定、或从未对照过官方原文的都要标出来（年度日程表里的行自带对照时刻）。 */
export function EventTags({ event }: { readonly event: MacroEvent }) {
  return (
    <>
      {event.tentative ? (
        <span className="ptag ptag--soon" title="官方尚未确认的暂定日期">
          暂定
        </span>
      ) : null}
      {event.verified || event.verified_ms !== null ? null : (
        <span className="ptag ptag--delayed" title="来自内置日程表，没有对照过官方日程">
          未校验
        </span>
      )}
    </>
  );
}
