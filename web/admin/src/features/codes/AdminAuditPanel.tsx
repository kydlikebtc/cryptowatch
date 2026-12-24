import { Chip } from "../../../../src/components/badges.tsx";
import type { ChipProps } from "../../../../src/components/badges.tsx";
import { Panel } from "../../../../src/components/Panel.tsx";
import { StateView } from "../../../../src/components/StateView.tsx";
import type { AdminAudit, AdminEntry } from "../../api/schemas.ts";
import { DataTable } from "../../components/DataTable.tsx";
import type { Column } from "../../components/DataTable.tsx";
import { ResourceView } from "../../components/ResourceView.tsx";
import { When } from "../../components/When.tsx";
import type { Resource } from "../../lib/useResource.ts";

const ACTION_TEXT: Readonly<Record<string, string>> = {
  login: "登录",
  logout: "退出",
  "codes.create": "发码",
  "codes.revoke": "吊销",
  "codes.restore": "恢复",
  "codes.extend": "延期",
  "codes.edit": "修改",
  "sessions.kick": "踢出会话",
};

interface Outcome {
  readonly text: string;
  readonly tone: NonNullable<ChipProps["tone"]>;
}

const OUTCOMES: Readonly<Record<string, Outcome>> = {
  ok: { text: "成功", tone: "accent" },
  started: { text: "结果未知", tone: "warn" },
  failed: { text: "失败", tone: "warn" },
  unchanged: { text: "没有变化", tone: "muted" },
  not_found: { text: "对象不存在", tone: "muted" },
  invalid_token: { text: "口令错误", tone: "warn" },
};

function OutcomeChip({ value }: { readonly value: unknown }) {
  const code = typeof value === "string" ? value : "";
  const { text, tone } = OUTCOMES[code] ?? { text: code === "" ? "没有记录" : code, tone: "muted" as const };
  return <Chip tone={tone}>{text}</Chip>;
}

/** 命令行的改动也写进同一张表，来源不是 IP。 */
const CLI_SOURCE = "cli";

/** 除结果外的细节，按 `键=值` 平铺。 */
function detailText(detail: AdminEntry["detail"]): string {
  return Object.entries(detail)
    .filter(([key]) => key !== "outcome")
    .map(([key, value]) => `${key}=${typeof value === "string" ? value : JSON.stringify(value)}`)
    .join(" ");
}

const COLUMNS: readonly Column<AdminEntry>[] = [
  { header: "时间", render: (entry) => <When ms={entry.at_ms} /> },
  { header: "操作", render: (entry) => ACTION_TEXT[entry.action] ?? entry.action },
  { header: "对象", render: (entry) => <span className="num">{entry.target}</span> },
  { header: "结果", render: (entry) => <OutcomeChip value={entry.detail["outcome"]} /> },
  { header: "细节", render: (entry) => <span className="num cell--wrap">{detailText(entry.detail)}</span> },
  { header: "来源", render: ({ ip }) => (ip === CLI_SOURCE ? "命令行" : <span className="num">{ip}</span>) },
];

export function AdminAuditPanel({ resource }: { readonly resource: Resource<AdminAudit> }) {
  return (
    <Panel title="管理操作审计" meta="先记开始再执行；「结果未知」表示执行中途断了，请核对列表">
      <ResourceView resource={resource}>
        {({ entries }) =>
          entries.length === 0 ? (
            <StateView kind="empty" title="还没有管理操作" />
          ) : (
            <DataTable caption="管理操作审计" columns={COLUMNS} rows={entries} rowKey={(entry) => entry.id} />
          )
        }
      </ResourceView>
    </Panel>
  );
}
