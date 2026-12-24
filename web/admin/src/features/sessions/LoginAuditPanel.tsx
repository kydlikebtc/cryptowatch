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
import { SharingHints } from "./SharingHints.tsx";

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
    render: ({ result, evicted }) => (
      <>
        <Chip tone={result === SUCCESS ? "accent" : "warn"}>{RESULT_TEXT[result] ?? result}</Chip>
        {evicted > 0 ? <span className="unit">挤下线 {fmtInt(evicted)} 台</span> : null}
      </>
    ),
  },
  { header: "订阅码", render: (entry) => codeName(entry) },
  { header: "来源", render: (entry) => <span className="num">{entry.ip}</span> },
  { header: "浏览器", render: (entry) => <span className="cell--wrap">{entry.user_agent}</span> },
];

interface AuditViewProps {
  readonly audit: LoginAudit;
  readonly codeId: number | null;
}

function AuditView({ audit, codeId }: AuditViewProps) {
  const { entries, total, truncated, sharing } = audit;
  return (
    <>
      <SharingHints sharing={sharing} linked={codeId === null} />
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

export interface LoginAuditPanelProps {
  /** 只看这个订阅码；null 看全部。取消筛选在会话面板上。 */
  readonly codeId: number | null;
}

export function LoginAuditPanel({ codeId }: LoginAuditPanelProps) {
  const [hours, setHours] = useState<number>(ADMIN_CONFIG.auditHours[0]);
  const load = useCallback(() => fetchLoginAudit(hours, codeId), [hours, codeId]);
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
    <Panel title="登录审计" meta={codeId === null ? null : `只看 #${codeId} 的登录记录`} actions={range}>
      <ResourceView resource={resource}>{(audit) => <AuditView audit={audit} codeId={codeId} />}</ResourceView>
    </Panel>
  );
}
