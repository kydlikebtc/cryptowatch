import type { SentinelEvent } from "../../../contract/index.ts";
import { fmtAge, fmtDateTime } from "../../../lib/format.ts";
import { fmtLevel } from "../../../lib/formatMarket.ts";
import { SentinelStatsBadge } from "../../sentinel-stats/SentinelStatsBadge.tsx";
import { DirMark } from "../DirMark.tsx";
import { SEVERITY_TEXT } from "./sentinelModel.ts";

export interface SentinelItemProps {
  readonly event: SentinelEvent;
  /** 类别的中文名（来自块里的 counts_24h）。 */
  readonly catName: string;
  /** 刚到的新事件：高亮并标「新」。 */
  readonly fresh: boolean;
  readonly nowMs: number;
}

/**
 * 哨兵流里的一条事件。标题、要点行、上下文行、明细都来自服务端的数据：
 * 一律作为纯文本交给 React 渲染（自动转义），不拼 HTML。
 */
export function SentinelItem({ event, catName, fresh, nowMs }: SentinelItemProps) {
  return (
    <li className={`sev sev--${event.severity}${fresh ? " is-fresh" : ""}`} data-testid="sentinel-item">
      <div className="sev__head">
        <span className={`sev__tag sev__tag--${event.severity}`}>{SEVERITY_TEXT[event.severity]}</span>
        <span className="sev__cat">{catName}</span>
        <DirMark dir={event.dir} wording="bias" />
        {fresh ? <span className="sev__new">新</span> : null}
        <time className="sev__time" dateTime={new Date(event.ts_ms).toISOString()} title={fmtDateTime(event.ts_ms)}>
          {fmtAge(nowMs - event.ts_ms)}
        </time>
      </div>
      <p className="sev__title">
        {event.title}
        {event.price === null ? null : <span className="sev__px num">@ {fmtLevel(event.price)}</span>}
      </p>
      {event.lines.length === 0 ? null : (
        <ul className="sev__lines">
          {event.lines.map((line, index) => (
            <li key={index}>{line}</li>
          ))}
        </ul>
      )}
      <p className={event.context === null ? "sev__ctx tone-na" : "sev__ctx"}>{event.context ?? "箱体状态暂不可用"}</p>
      <dl className="sev__kv">
        {event.kv.map(([key, value], index) => (
          <div key={index}>
            <dt>{key}</dt>
            <dd>{value}</dd>
          </div>
        ))}
        <div className="sev__rule">
          <dt>规则</dt>
          <dd>
            {event.rule_id}
            <SentinelStatsBadge event={event} nowMs={nowMs} />
          </dd>
        </div>
      </dl>
    </li>
  );
}
