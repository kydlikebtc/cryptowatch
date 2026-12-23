import { useState } from "react";
import { Link } from "react-router";

import { Chip } from "../../../../src/components/badges.tsx";
import type { ChipProps } from "../../../../src/components/badges.tsx";
import { Panel } from "../../../../src/components/Panel.tsx";
import { StateView } from "../../../../src/components/StateView.tsx";
import { DASH, fmtDate } from "../../../../src/lib/format.ts";
import { extendCode, revokeCode } from "../../api/client.ts";
import { CodeStateSchema } from "../../api/schemas.ts";
import type { CodeRow, CodeState, Codes } from "../../api/schemas.ts";
import { ConfirmButton } from "../../components/ConfirmButton.tsx";
import { DataTable } from "../../components/DataTable.tsx";
import type { Column } from "../../components/DataTable.tsx";
import { Notice } from "../../components/Notice.tsx";
import { ResourceView } from "../../components/ResourceView.tsx";
import { fmtRemaining } from "../../lib/format.ts";
import { useAction } from "../../lib/useAction.ts";
import type { Resource } from "../../lib/useResource.ts";
import { ExtendControl } from "./ExtendControl.tsx";

const STATE_TEXT: Readonly<Record<CodeState, string>> = {
  active: "有效",
  expired: "已过期",
  revoked: "已吊销",
};
const STATE_TONE: Readonly<Record<CodeState, NonNullable<ChipProps["tone"]>>> = {
  active: "accent",
  expired: "warn",
  revoked: "muted",
};

type StateFilter = CodeState | "all";

interface Filter {
  readonly state: StateFilter;
  readonly text: string;
}

function matches(row: CodeRow, { state, text }: Filter): boolean {
  if (state !== "all" && row.state !== state) return false;
  const needle = text.trim().toLowerCase();
  return `#${row.id} ${row.label} ${row.note ?? ""}`.toLowerCase().includes(needle);
}

interface FilterBarProps {
  readonly filter: Filter;
  readonly onChange: (filter: Filter) => void;
}

function FilterBar({ filter, onChange }: FilterBarProps) {
  return (
    <div className="adminform">
      <label className="field">
        <span className="field__label">状态</span>
        <select
          className="field__input"
          value={filter.state}
          onChange={(event) => {
            onChange({ ...filter, state: event.target.value as StateFilter });
          }}
        >
          <option value="all">全部</option>
          {CodeStateSchema.options.map((state) => (
            <option key={state} value={state}>
              {STATE_TEXT[state]}
            </option>
          ))}
        </select>
      </label>
      <label className="field field--grow">
        <span className="field__label">搜索</span>
        <input
          className="field__input"
          type="search"
          placeholder="标签、备注或 #编号"
          value={filter.text}
          onChange={(event) => {
            onChange({ ...filter, text: event.target.value });
          }}
        />
      </label>
    </div>
  );
}

function DevicesCell({ row }: { readonly row: CodeRow }) {
  const count = <span className="num">{`${row.active_devices}/${row.max_devices}`}</span>;
  if (row.active_devices === 0) return count;
  return (
    <Link className="ext" to={`/sessions?code_id=${row.id}`} aria-label={`查看 #${row.id} 的会话`}>
      {count}
    </Link>
  );
}

const INFO_COLUMNS: readonly Column<CodeRow>[] = [
  { header: "编号", render: (row) => <span className="num">#{row.id}</span> },
  { header: "标签", render: (row) => row.label },
  { header: "状态", render: (row) => <Chip tone={STATE_TONE[row.state]}>{STATE_TEXT[row.state]}</Chip> },
  { header: "创建", render: (row) => <span className="num">{fmtDate(row.created_ms)}</span> },
  { header: "设备", align: "right", render: (row) => <DevicesCell row={row} /> },
  { header: "备注", render: (row) => row.note ?? DASH },
];

function expiryColumn(nowMs: number): Column<CodeRow> {
  return {
    header: "到期",
    render: (row) => (
      <>
        <span className="num">{fmtDate(row.expires_ms)}</span>
        {row.state === "active" ? <span className="unit">{fmtRemaining(row.expires_ms, nowMs)}</span> : null}
      </>
    ),
  };
}

export interface CodesPanelProps {
  readonly resource: Resource<Codes>;
  /** 改动之后通知页面刷新列表与审计。 */
  readonly onChanged: () => void;
}

export function CodesPanel({ resource, onChanged }: CodesPanelProps) {
  const [filter, setFilter] = useState<Filter>({ state: "all", text: "" });
  const { busy, notice, run } = useAction();

  // 失败也刷新：可能是别处已经改过了，审计里也多了一行。
  const act = (task: () => Promise<string>): void => {
    void run(task).then(onChanged);
  };
  const actions: Column<CodeRow> = {
    header: "操作",
    render: ({ id, state }) =>
      state === "revoked" ? null : (
        <span className="confirm">
          <ExtendControl
            codeId={id}
            disabled={busy}
            onExtend={(days) => {
              act(async () => `已延期 #${id} 到 ${fmtDate(await extendCode(id, days))}`);
            }}
          />
          <ConfirmButton
            action="吊销"
            subject={`#${id}`}
            disabled={busy}
            onConfirm={() => {
              act(async () => `已吊销 #${id}，踢下线 ${await revokeCode(id)} 个会话`);
            }}
          />
        </span>
      ),
  };

  return (
    <Panel title="全部订阅码">
      <FilterBar filter={filter} onChange={setFilter} />
      <Notice notice={notice} />
      <ResourceView resource={resource}>
        {({ codes, now_ms }) => {
          const rows = codes.filter((row) => matches(row, filter));
          if (rows.length === 0) {
            return <StateView kind="empty" title={codes.length === 0 ? "还没有订阅码" : "没有符合条件的订阅码"} />;
          }
          const columns = [...INFO_COLUMNS, expiryColumn(now_ms), actions];
          return <DataTable caption="订阅码" columns={columns} rows={rows} rowKey={(row) => row.id} />;
        }}
      </ResourceView>
    </Panel>
  );
}
