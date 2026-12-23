import { Panel } from "../../../../src/components/Panel.tsx";
import { StateView } from "../../../../src/components/StateView.tsx";
import { DASH, fmtInt } from "../../../../src/lib/format.ts";
import type { Archive, ArchiveState, Health } from "../../api/schemas.ts";
import { DataTable } from "../../components/DataTable.tsx";
import type { Column } from "../../components/DataTable.tsx";
import { When } from "../../components/When.tsx";
import { fmtBytes } from "../../lib/format.ts";

export function StreamsPanel({ sse }: Pick<Health, "sse">) {
  return (
    <Panel title="实时连接" meta="当前 / 上限">
      <p className="bignum num">
        {fmtInt(sse.streams)} / {fmtInt(sse.max_streams)}
      </p>
    </Panel>
  );
}

interface CountRow {
  readonly kind: string;
  readonly name: string;
  readonly count: number;
}

const COUNT_COLUMNS: readonly Column<CountRow>[] = [
  { header: "结果", render: (row) => row.kind },
  { header: "块 / 原因", render: (row) => <span className="num">{row.name}</span> },
  { header: "次数", align: "right", render: (row) => <span className="num">{fmtInt(row.count)}</span> },
];

export function IngestPanel({ ingest }: Pick<Health, "ingest">) {
  const rows: readonly CountRow[] = [
    ...ingest.rejected.map(({ status, error, count }) => ({ kind: `拒绝 ${status}`, name: error, count })),
    ...ingest.accepted.map(({ block, count }) => ({ kind: "接受", name: block, count })),
  ];
  return (
    <Panel title="写入口计数" meta="本次启动以来">
      {rows.length === 0 ? (
        <StateView kind="empty" title="本次启动以来还没有收到推送" />
      ) : (
        <DataTable
          caption="写入口计数"
          columns={COUNT_COLUMNS}
          rows={rows}
          rowKey={(row) => `${row.kind}/${row.name}`}
        />
      )}
    </Panel>
  );
}

const ARCHIVE_TEXT: Readonly<Record<Exclude<ArchiveState, "ok">, string>> = {
  disabled: "没有启用归档",
  missing: "归档库还没有数据",
  unsupported: "归档库不是 SQLite，这里不统计",
  error: "归档库读不出来，详见中继日志",
};

type ArchiveBlock = Archive["blocks"][number];

const ARCHIVE_COLUMNS: readonly Column<ArchiveBlock>[] = [
  { header: "块", render: (row) => <span className="num">{row.name}</span> },
  { header: "行数", align: "right", render: (row) => <span className="num">{fmtInt(row.rows)}</span> },
  { header: "最早", render: (row) => <When ms={row.oldest_ms} /> },
  { header: "最新", render: (row) => <When ms={row.newest_ms} /> },
];

export function ArchivePanel({ archive }: Pick<Health, "archive">) {
  if (archive.state !== "ok") {
    const kind = archive.state === "error" ? "error" : "no_data";
    return (
      <Panel title="快照归档">
        <StateView kind={kind} title={ARCHIVE_TEXT[archive.state]} />
      </Panel>
    );
  }
  const total = archive.rows === null ? DASH : fmtInt(archive.rows);
  return (
    <Panel title="快照归档" meta={`共 ${total} 行，库文件 ${fmtBytes(archive.bytes)}`}>
      {archive.blocks.length === 0 ? (
        <StateView kind="no_data" title="归档表是空的" />
      ) : (
        <DataTable
          caption="快照归档"
          columns={ARCHIVE_COLUMNS}
          rows={archive.blocks}
          rowKey={(row) => row.name}
        />
      )}
    </Panel>
  );
}
