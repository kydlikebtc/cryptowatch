import { useCallback, useState } from "react";

import { Chip } from "../../../../src/components/badges.tsx";
import { Panel } from "../../../../src/components/Panel.tsx";
import { StateView } from "../../../../src/components/StateView.tsx";
import { fmtInt } from "../../../../src/lib/format.ts";
import { fetchLoginAudit } from "../../api/client.ts";
import type { LoginAudit, LoginEntry } from "../../api/schemas.ts";
import { DataTable } from "../../components/DataTable.tsx";
import type { Column } from "../../components/DataTable.tsx";
import { ResourceView } from "../../components/ResourceView.tsx";
import { When } from "../../components/When.tsx";
import { ADMIN_CONFIG } from "../../config.ts";
import { useResource } from "../../lib/useResource.ts";
import { codeName } from "./names.ts";

const RESULT_TEXT: Readonly<Record<string, string>> = {
  success: "成功",
  invalid_code: "订阅码无效",
  expired: "订阅码已过期",
  revoked: "订阅码已吊销",
  rate_limited: "被限速",
};
const SUCCESS = "success";
const HOURS_PER_DAY = 24;

const COLUMNS: readonly Column<LoginEntry>[] = [
  { header: "时间", render: (entry) => <When ms={entry.at_ms} /> },
  {
    header: "结果",
    render: ({ result }) => (
      <Chip tone={result === SUCCESS ? "accent" : "warn"}>{RESULT_TEXT[result] ?? result}</Chip>
    ),
  },
  { header: "订阅码", render: (entry) => codeName(entry) },
  { header: "来源", render: (entry) => <span className="num">{entry.ip}</span> },
  { header: "浏览器", render: (entry) => <span className="cell--wrap">{entry.user_agent}</span> },
];

/** 来源数超过设备上限的订阅码。换网络、换地点也会增加来源数，所以只是提示。 */
function SharingHints({ sharing }: Pick<LoginAudit, "sharing">) {
  const suspected = sharing.codes.filter((row) => row.suspected);
  if (suspected.length === 0) return null;
  return (
    <ul className="hints" aria-label="疑似共享">
      {suspected.map((row) => (
        <li key={row.code_id} className="notice notice--warn">
          <strong>{codeName(row)}</strong> 最近 {sharing.window_h} 小时从 {row.distinct_ips} 个不同来源登录过，超过设备上限{" "}
          {row.max_devices}，疑似共享（换网络也会增加来源数，仅供参考）
        </li>
      ))}
    </ul>
  );
}

function AuditView({ audit }: { readonly audit: LoginAudit }) {
  const { entries, total, truncated, sharing } = audit;
  return (
    <>
      <SharingHints sharing={sharing} />
      {truncated ? (
        <p className="note">
          共 {fmtInt(total)} 条，只显示最近 {fmtInt(entries.length)} 条
        </p>
      ) : null}
      {entries.length === 0 ? (
        <StateView kind="empty" title="这段时间没有登录记录" />
      ) : (
        <DataTable caption="登录审计" columns={COLUMNS} rows={entries} rowKey={(entry) => entry.id} />
      )}
    </>
  );
}

export function LoginAuditPanel() {
  const [hours, setHours] = useState<number>(ADMIN_CONFIG.auditHours[0]);
  const load = useCallback(() => fetchLoginAudit(hours), [hours]);
  const resource = useResource(load);
  const range = (
    <label className="field">
      <span className="field__label">时间范围</span>
      <select
        className="field__input"
        value={hours}
        onChange={(event) => {
          setHours(Number(event.target.value));
        }}
      >
        {ADMIN_CONFIG.auditHours.map((option) => (
          <option key={option} value={option}>
            最近 {option / HOURS_PER_DAY} 天
          </option>
        ))}
      </select>
    </label>
  );
  return (
    <Panel title="登录审计" actions={range}>
      <ResourceView resource={resource}>{(audit) => <AuditView audit={audit} />}</ResourceView>
    </Panel>
  );
}
