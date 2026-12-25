import { Chip } from "../../../../src/components/badges.tsx";
import { Panel } from "../../../../src/components/Panel.tsx";
import { StateView } from "../../../../src/components/StateView.tsx";
import { DASH, fmtDuration } from "../../../../src/lib/format.ts";
import type { Health, HealthSource } from "../../api/schemas.ts";
import { DataTable } from "../../components/DataTable.tsx";
import type { Column } from "../../components/DataTable.tsx";
import { When } from "../../components/When.tsx";

function columns(nowMs: number): readonly Column<HealthSource>[] {
  return [
    { header: "数据源", render: (row) => row.source },
    { header: "所属块", render: (row) => <span className="num">{row.block}</span> },
    { header: "状态", render: (row) => (row.ok ? <Chip tone="accent">正常</Chip> : <Chip tone="warn">异常</Chip>) },
    {
      header: "上次成功",
      render: (row) => (row.last_ok_ms === null ? "从未成功" : <When ms={row.last_ok_ms} nowMs={nowMs} />),
    },
    { header: "耗时", align: "right", render: (row) => fmtDuration(row.latency_ms) },
    {
      header: "错误",
      render: (row) => (row.error === null ? DASH : <span className="cell--wrap">{row.error}</span>),
    },
  ];
}

export function SourcesPanel({ health }: { readonly health: Health }) {
  // 出问题的排最前；同一组内保持块的顺序。
  const rows = [...health.sources].sort((a, b) => Number(a.ok) - Number(b.ok));
  return (
    <Panel title="数据源" meta="由各个块随数据一起上报">
      {rows.length === 0 ? (
        <StateView kind="empty" title="没有块上报数据源" />
      ) : (
        <DataTable
          caption="数据源"
          columns={columns(health.now_ms)}
          rows={rows}
          rowKey={(row) => `${row.block}/${row.source}`}
        />
      )}
    </Panel>
  );
}
