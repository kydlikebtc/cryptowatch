import { useSearchParams } from "react-router";

import { PageHead } from "../components/PageHead.tsx";
import { LoginAuditPanel } from "../features/sessions/LoginAuditPanel.tsx";
import { SessionsPanel } from "../features/sessions/SessionsPanel.tsx";

/** 地址栏里的编号；不是正整数就当没有筛选。 */
function readCodeId(raw: string | null): number | null {
  const id = Number(raw ?? Number.NaN);
  return Number.isSafeInteger(id) && id > 0 ? id : null;
}

export function SessionsPage() {
  const [params] = useSearchParams();
  const codeId = readCodeId(params.get("code_id"));
  return (
    <div className="page">
      <PageHead title="在线会话" sub="最近 3 分钟内有过请求算在线；时间按本机时区显示" />
      <SessionsPanel codeId={codeId} />
      <LoginAuditPanel codeId={codeId} />
    </div>
  );
}
