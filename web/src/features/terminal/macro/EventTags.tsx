import { InfoTip } from "../../../components/InfoTip.tsx";
import type { MacroEvent } from "../../../contract/index.ts";

const TENTATIVE_HINT = "官方尚未确认的暂定日期";
const UNVERIFIED_HINT = "来自内置日程表，没有对照过官方日程";

/** 事件日期有多可信：官方还没定、或从未对照过官方原文的都要标出来（年度日程表里的行自带对照时刻）。 */
export function EventTags({ event }: { readonly event: MacroEvent }) {
  return (
    <>
      {event.tentative ? (
        <InfoTip text={TENTATIVE_HINT} title={TENTATIVE_HINT} className="ptag ptag--soon">
          暂定
        </InfoTip>
      ) : null}
      {event.verified || event.verified_ms !== null ? null : (
        <InfoTip text={UNVERIFIED_HINT} title={UNVERIFIED_HINT} className="ptag ptag--delayed">
          未校验
        </InfoTip>
      )}
    </>
  );
}
