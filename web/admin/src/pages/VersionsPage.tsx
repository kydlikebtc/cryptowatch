import { Panel } from "../../../src/components/Panel.tsx";
import { StateView } from "../../../src/components/StateView.tsx";
import { fetchVersions } from "../api/client.ts";
import type { HistoryRow, Versions } from "../api/schemas.ts";
import { DataTable } from "../components/DataTable.tsx";
import type { Column } from "../components/DataTable.tsx";
import { PageHead } from "../components/PageHead.tsx";
import { ResourceView } from "../components/ResourceView.tsx";
import { When } from "../components/When.tsx";
import { ScorerPanel } from "../features/versions/ScorerPanel.tsx";
import { useResource } from "../lib/useResource.ts";

type VersionRow = Omit<HistoryRow, "first_seen_ms"> & { readonly first_seen_ms: number | null };

const COLUMNS: readonly Column<VersionRow>[] = [
  { header: "块", render: (row) => <span className="num">{row.block}</span> },
  { header: "版本项", render: (row) => <span className="num">{row.key}</span> },
  { header: "版本", render: (row) => <span className="num">{row.version}</span> },
  { header: "首次出现", render: (row) => <When ms={row.first_seen_ms} /> },
  { header: "最近出现", render: (row) => <When ms={row.last_seen_ms} /> },
];

interface VersionTableProps {
  readonly title: string;
  readonly meta: string;
  readonly empty: string;
  readonly rows: readonly VersionRow[];
}

function VersionTable({ title, meta, empty, rows }: VersionTableProps) {
  return (
    <Panel title={title} meta={meta}>
      {rows.length === 0 ? (
        <StateView kind="empty" title={empty} />
      ) : (
        <DataTable
          caption={title}
          columns={COLUMNS}
          rows={rows}
          rowKey={(row) => `${row.block}/${row.key}/${row.version}`}
        />
      )}
    </Panel>
  );
}

function VersionsView({ versions }: { readonly versions: Versions }) {
  const current = versions.blocks.flatMap(({ block, versions: rows }) => rows.map((row) => ({ block, ...row })));
  return (
    <>
      <ScorerPanel scorer={versions.scorer} />
      <VersionTable title="当前版本" meta="各块最近一份数据带的版本" empty="还没有收到任何块" rows={current} />
      <VersionTable
        title="历史版本"
        meta="已被替换；最近出现时刻最多偏早几分钟"
        empty="没有被替换过的版本"
        rows={versions.history}
      />
    </>
  );
}

export function VersionsPage() {
  const resource = useResource(fetchVersions);
  return (
    <div className="page">
      <PageHead title="规则版本" sub="只读；改规则要改规则文件并重启对应服务" />
      <ResourceView resource={resource}>{(versions) => <VersionsView versions={versions} />}</ResourceView>
    </div>
  );
}
