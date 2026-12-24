import { Panel } from "../../../../src/components/Panel.tsx";
import { StateView } from "../../../../src/components/StateView.tsx";
import { fmtDateTime, fmtInt } from "../../../../src/lib/format.ts";
import type { Health } from "../../api/schemas.ts";
import { DataTable } from "../../components/DataTable.tsx";
import type { Column } from "../../components/DataTable.tsx";

const STATUSES = ["2xx", "3xx", "4xx", "5xx"] as const;
const SERVER_ERROR = "5xx";

/** 不是接口的两类；其余原样显示接口模板。 */
const ROUTE_TEXT: Readonly<Record<string, string>> = {
  static: "前端文件",
  unmatched: "未知路径",
};

interface RouteRow {
  readonly route: string;
  readonly counts: Readonly<Record<string, number>>;
  readonly total: number;
}

function countOf(row: RouteRow, status: string): number {
  return row.counts[status] ?? 0;
}

/** 按接口合并成一行；出过 5xx 的排最前，其余按次数。 */
function byRoute(rows: Health["requests"]["rows"]): readonly RouteRow[] {
  const merged = rows.reduce<Readonly<Record<string, RouteRow>>>((found, { route, status, count }) => {
    const row = found[route] ?? { route, counts: {}, total: 0 };
    const next = { route, counts: { ...row.counts, [status]: count }, total: row.total + count };
    return { ...found, [route]: next };
  }, {});
  return Object.values(merged).sort(
    (a, b) => countOf(b, SERVER_ERROR) - countOf(a, SERVER_ERROR) || b.total - a.total,
  );
}

function Count({ value }: { readonly value: number }) {
  return <span className={value === 0 ? "num tone-na" : "num"}>{fmtInt(value)}</span>;
}

const COLUMNS: readonly Column<RouteRow>[] = [
  { header: "接口", render: ({ route }) => ROUTE_TEXT[route] ?? <span className="num">{route}</span> },
  ...STATUSES.map(
    (status): Column<RouteRow> => ({
      header: status,
      align: "right",
      render: (row) => <Count value={countOf(row, status)} />,
    }),
  ),
  { header: "合计", align: "right", render: (row) => <Count value={row.total} /> },
];

export function RequestsPanel({ requests }: Pick<Health, "requests">) {
  const rows = byRoute(requests.rows);
  const since = `最近 ${requests.window_min} 分钟，自 ${fmtDateTime(requests.since_ms)} 起（重启清零）`;
  return (
    <Panel title="用户端请求" meta={since}>
      {rows.length === 0 ? (
        <StateView kind="empty" title="这段时间没有用户端请求" />
      ) : (
        <DataTable caption="用户端请求" columns={COLUMNS} rows={rows} rowKey={(row) => row.route} />
      )}
    </Panel>
  );
}
