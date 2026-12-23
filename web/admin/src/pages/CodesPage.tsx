import { useCallback } from "react";

import { fetchAdminAudit, fetchCodes } from "../api/client.ts";
import type { IssuedCode } from "../api/schemas.ts";
import { PageHead } from "../components/PageHead.tsx";
import { AdminAuditPanel } from "../features/codes/AdminAuditPanel.tsx";
import { CodesPanel } from "../features/codes/CodesPanel.tsx";
import { CreateCodesForm } from "../features/codes/CreateCodesForm.tsx";
import { IssuedCodes } from "../features/codes/IssuedCodes.tsx";
import { useResource } from "../lib/useResource.ts";

export interface CodesPageProps {
  /** 还没清除的明文（最近发的在前）。 */
  readonly issued: readonly IssuedCode[];
  readonly onIssued: (codes: readonly IssuedCode[]) => void;
}

export function CodesPage({ issued, onIssued }: CodesPageProps) {
  const codes = useResource(fetchCodes);
  const audit = useResource(fetchAdminAudit);
  const { reload: reloadCodes } = codes;
  const { reload: reloadAudit } = audit;
  const refresh = useCallback(() => {
    reloadCodes();
    reloadAudit();
  }, [reloadCodes, reloadAudit]);

  return (
    <div className="page">
      <PageHead title="订阅码" sub="时间按本机时区显示" />
      <CreateCodesForm
        onCreated={(created) => {
          onIssued([...created, ...issued]);
          refresh();
        }}
      />
      {issued.length > 0 ? (
        <IssuedCodes
          codes={issued}
          onClear={() => {
            onIssued([]);
          }}
        />
      ) : null}
      <CodesPanel resource={codes} onChanged={refresh} />
      <AdminAuditPanel resource={audit} />
    </div>
  );
}
