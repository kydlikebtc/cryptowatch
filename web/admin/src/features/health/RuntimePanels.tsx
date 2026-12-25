import { Panel } from "../../../../src/components/Panel.tsx";
import { StateView } from "../../../../src/components/StateView.tsx";
import { DASH, fmtInt, fmtPct } from "../../../../src/lib/format.ts";
import type { Archive, ArchiveState, Health } from "../../api/schemas.ts";
import { DataTable } from "../../components/DataTable.tsx";
import type { Column } from "../../components/DataTable.tsx";
import { When } from "../../components/When.tsx";
import { fmtBytes } from "../../lib/format.ts";
import { windowNote, windowText } from "./countWindow.ts";

export function StreamsPanel({ sse }: Pick<Health, "sse">) {
  return (
    <Panel title="实时连接" meta="当前 / 上限">
      <p className="bignum num">
        {fmtInt(sse.streams)} / {fmtInt(sse.max_streams)}
      </p>
    </Panel>
  );
}

/** 实时价不是数据块，中继把它记在这个名字下。 */
const PRICE_NAME = "price";
/** 两位小数能显示的最小份额（%）。 */
const MIN_SHOWN_PCT = 0.01;

interface CountRow {
  readonly kind: string;
  readonly name: string;
  readonly count: number;
  readonly share: string;
}

function sumOf(rows: readonly { readonly count: number }[]): number {
  return rows.reduce((total, { count }) => total + count, 0);
}

/** 占比：极少数的拒绝不能四舍五入成 0%，其余的也不能凑成 100%。 */
function shareText(count: number, total: number): string {
  const pct = (count / total) * 100;
  if (count > 0 && pct < MIN_SHOWN_PCT) return `<${MIN_SHOWN_PCT}%`;
  if (count < total && pct > 100 - MIN_SHOWN_PCT) return `>${100 - MIN_SHOWN_PCT}%`;
  return fmtPct(pct, { signed: false });
}

const COUNT_COLUMNS: readonly Column<CountRow>[] = [
  { header: "结果", render: (row) => row.kind },
  { header: "块 / 原因", render: (row) => <span className="num">{row.name}</span> },
  { header: "次数", align: "right", render: (row) => <span className="num">{fmtInt(row.count)}</span> },
  { header: "占比", align: "right", render: (row) => <span className="num">{row.share}</span> },
];

export function IngestPanel({ ingest }: Pick<Health, "ingest">) {
  const accepted = sumOf(ingest.accepted);
  const rejected = sumOf(ingest.rejected);
  const total = accepted + rejected;
  const rows: readonly CountRow[] = [
    ...ingest.rejected.map(({ status, error, count }) => ({ kind: `拒绝 ${status}`, name: error, count })),
    ...ingest.accepted.map(({ block, count }) => ({
      kind: "接受",
      name: block === PRICE_NAME ? "实时价" : block,
      count,
    })),
  ].map((row) => ({ ...row, share: shareText(row.count, total) }));
  const totals = `：接受 ${fmtInt(accepted)}，拒绝 ${fmtInt(rejected)}（${shareText(rejected, total)}）`;
  return (
    <Panel title="写入口计数" meta={`${windowNote(ingest)}${total === 0 ? "" : totals}`}>
      {total === 0 ? (
        <StateView kind="empty" title={`${windowText(ingest)}没有收到推送`} />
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
