import { Link } from "react-router";

import type { LoginAudit, SharingRow } from "../../api/schemas.ts";
import { codeName } from "./names.ts";

/** 命中的原因 → 说明；没有登记的原样显示原因代号。 */
const REASON_TEXT: Readonly<Record<string, (row: SharingRow) => string>> = {
  too_many_sources: (row) => `来自 ${row.distinct_ips} 个不同来源，超过设备上限 ${row.max_devices}`,
  fast_network_switch: (row) =>
    `在 ${row.distinct_nets} 个网段之间切换，最短只隔 ${row.min_gap_min ?? 0} 分钟`,
  frequent_evictions: (row) => `挤下线 ${row.evictions} 次`,
};

function reasonsOf(row: SharingRow): string {
  return row.reasons.map((reason) => REASON_TEXT[reason]?.(row) ?? reason).join("；");
}

export interface SharingHintsProps extends Pick<LoginAudit, "sharing"> {
  /** 是否附上「看这个码的登录记录」；已经只看一个码时不用。 */
  readonly linked: boolean;
}

/** 疑似多人共用的订阅码与原因。换网络、换地点也会这样，所以只提示，不自动处置。 */
export function SharingHints({ sharing, linked }: SharingHintsProps) {
  const suspected = sharing.codes.filter((row) => row.suspected);
  if (suspected.length === 0) return null;
  return (
    <ul className="hints" aria-label="疑似共享">
      {suspected.map((row) => (
        <li key={row.code_id} className="notice notice--warn">
          <strong>{codeName(row)}</strong> 疑似共享（最近 {sharing.window_h} 小时）：{reasonsOf(row)}
          。换网络、换地点也会这样，仅供参考。
          {linked ? (
            <Link
              className="ext"
              to={`/sessions?code_id=${row.code_id}`}
              aria-label={`看这个码的登录记录 #${row.code_id}`}
            >
              看这个码的登录记录
            </Link>
          ) : null}
        </li>
      ))}
    </ul>
  );
}
