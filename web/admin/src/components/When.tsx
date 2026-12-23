import { DASH, fmtAge, fmtDate, fmtDateTime } from "../../../src/lib/format.ts";

export interface WhenProps {
  readonly ms: number | null;
  /** 给出服务端当前时刻时，后面附上「多久以前」。 */
  readonly nowMs?: number;
}

/** 时刻，按浏览器所在时区显示；悬停可看带年份的日期。 */
export function When({ ms, nowMs }: WhenProps) {
  if (ms === null) return <span className="tone-na">{DASH}</span>;
  return (
    <time dateTime={new Date(ms).toISOString()} title={fmtDate(ms)}>
      <span className="num">{fmtDateTime(ms)}</span>
      {nowMs === undefined ? null : <span className="unit">{fmtAge(nowMs - ms)}</span>}
    </time>
  );
}
