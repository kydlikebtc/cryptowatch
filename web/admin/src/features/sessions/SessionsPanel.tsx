import { useCallback } from "react";
import { Link } from "react-router";

import { Chip } from "../../../../src/components/badges.tsx";
import { Panel } from "../../../../src/components/Panel.tsx";
import { StateView } from "../../../../src/components/StateView.tsx";
import { fetchSessions, kickSession } from "../../api/client.ts";
import type { SessionRow } from "../../api/schemas.ts";
import { ConfirmButton } from "../../components/ConfirmButton.tsx";
import { DataTable } from "../../components/DataTable.tsx";
import type { Column } from "../../components/DataTable.tsx";
import { Notice } from "../../components/Notice.tsx";
import { ResourceView } from "../../components/ResourceView.tsx";
import { When } from "../../components/When.tsx";
import { useAction } from "../../lib/useAction.ts";
import { useResource } from "../../lib/useResource.ts";
import { codeName } from "./names.ts";

function infoColumns(nowMs: number): readonly Column<SessionRow>[] {
  return [
    { header: "编号", render: (row) => <span className="num">#{row.id}</span> },
    { header: "订阅码", render: (row) => codeName(row) },
    {
      header: "状态",
      render: (row) => (row.online ? <Chip tone="accent">在线</Chip> : <Chip>离线</Chip>),
    },
    { header: "最近活动", render: (row) => <When ms={row.last_seen_ms} nowMs={nowMs} /> },
    { header: "登录时间", render: (row) => <When ms={row.created_ms} /> },
    { header: "来源", render: (row) => <span className="num">{row.ip}</span> },
    { header: "浏览器", render: (row) => <span className="cell--wrap">{row.user_agent}</span> },
  ];
}

function kickColumn(busy: boolean, onKick: (id: number) => void): Column<SessionRow> {
  return {
    header: "操作",
    render: ({ id }) => (
      <ConfirmButton
        action="踢出"
        subject={`#${id}`}
        disabled={busy}
        onConfirm={() => {
          onKick(id);
        }}
      />
    ),
  };
}

function CodeFilter({ codeId }: { readonly codeId: number }) {
  return (
    <>
      <span>只看订阅码 #{codeId}</span> <Link to="/sessions">看全部</Link>
    </>
  );
}

export interface SessionsPanelProps {
  /** 只看这个订阅码；null 看全部。 */
  readonly codeId: number | null;
}

export function SessionsPanel({ codeId }: SessionsPanelProps) {
  const load = useCallback(() => fetchSessions(codeId), [codeId]);
  const resource = useResource(load);
  const { busy, notice, run } = useAction();

  const kick = (id: number): void => {
    // 失败也刷新：多半是会话已经自己下线了。
    void run(async () => {
      await kickSession(id);
      return `已踢出会话 #${id}`;
    }).then(resource.reload);
  };
  const refresh = (
    <button type="button" className="btn btn--mini" onClick={resource.reload}>
      刷新
    </button>
  );

  return (
    <Panel title="会话" meta={codeId === null ? null : <CodeFilter codeId={codeId} />} actions={refresh}>
      <Notice notice={notice} />
      <ResourceView resource={resource}>
        {({ now_ms, sessions }) =>
          sessions.length === 0 ? (
            <StateView kind="empty" title="没有会话" />
          ) : (
            <DataTable
              caption="会话"
              columns={[...infoColumns(now_ms), kickColumn(busy, kick)]}
              rows={sessions}
              rowKey={(row) => row.id}
            />
          )
        }
      </ResourceView>
    </Panel>
  );
}
