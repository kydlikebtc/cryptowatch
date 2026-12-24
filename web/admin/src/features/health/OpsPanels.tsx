import { Chip } from "../../../../src/components/badges.tsx";
import type { ChipProps } from "../../../../src/components/badges.tsx";
import { Panel } from "../../../../src/components/Panel.tsx";
import { StateView } from "../../../../src/components/StateView.tsx";
import type { Ops, OpsAlert } from "../../api/schemas.ts";
import { DataTable } from "../../components/DataTable.tsx";
import type { Column } from "../../components/DataTable.tsx";
import { When } from "../../components/When.tsx";
import { fmtCadence } from "../../lib/format.ts";

const MS = 1000;

const SEVERITY: Readonly<Record<OpsAlert["severity"], { text: string; tone: NonNullable<ChipProps["tone"]> }>> = {
  info: { text: "提示", tone: "muted" },
  warn: { text: "注意", tone: "warn" },
  alert: { text: "告警", tone: "warn" },
};
const CHANNEL_TEXT: Readonly<Record<string, string>> = {
  telegram: "Telegram",
  feishu: "飞书",
  wecom: "企业微信",
};
const HEARTBEAT_TEXT: Readonly<Record<Ops["heartbeat"], string>> = {
  off: "没有配置心跳",
  pending: "心跳还没发过",
  ok: "心跳正常",
  failing: "心跳失败",
};

function channelNames(channels: Ops["channels"]): string {
  return channels.map(({ name }) => CHANNEL_TEXT[name] ?? name).join("、");
}

function delivery({ channels, heartbeat }: Ops): string {
  const where =
    channels.length === 0 ? "没有配置推送渠道，只记在这里与日志里" : `推送到 ${channelNames(channels)}`;
  return `${where}；${HEARTBEAT_TEXT[heartbeat]}`;
}

interface Trouble {
  readonly tone: "warn" | "error";
  readonly text: string;
}

/** 告警自己出了问题：这时「没有进行中的告警」不可信，要先说清楚。 */
function troubles(ops: Ops): readonly Trouble[] {
  const failing = ops.channels.filter((channel) => channel.failing);
  const found: readonly (Trouble | false)[] = [
    ops.state === "stopped" && { tone: "error", text: "没有在运行：出了问题不会有人通知你。原因见中继日志。" },
    ops.state === "stalled" && { tone: "error", text: "超过 2 分钟没有判断成功，下面的内容可能已经过时。原因见中继日志。" },
    failing.length > 0 && {
      tone: "warn",
      text: `${channelNames(failing)}最近一直发送失败，告警可能没有送到。可以用 admin ops-test 命令检查。`,
    },
    ops.heartbeat === "failing" && { tone: "warn", text: "心跳发不出去，外部监控可能会误报中继停机。" },
  ];
  return found.filter((trouble) => trouble !== false);
}

function What({ alert }: { readonly alert: OpsAlert }) {
  return (
    <div className="cell--wrap">
      {alert.title}
      {alert.lines.map((line) => (
        <div key={line} className="note">
          {line}
        </div>
      ))}
    </div>
  );
}

const SEVERITY_COLUMN: Column<OpsAlert> = {
  header: "级别",
  render: ({ severity }) => <Chip tone={SEVERITY[severity].tone}>{SEVERITY[severity].text}</Chip>,
};
const WHAT_COLUMN: Column<OpsAlert> = { header: "内容", render: (alert) => <What alert={alert} /> };

const rowKey = (alert: OpsAlert): string => `${alert.key}/${alert.opened_ms}`;

export function OpsPanel({ ops, nowMs }: { readonly ops: Ops; readonly nowMs: number }) {
  if (ops.state === "off") {
    return (
      <Panel title="运维告警">
        <StateView kind="no_data" title="没有启用运维告警（RELAY_OPS_ENABLED）" />
      </Panel>
    );
  }
  const columns: readonly Column<OpsAlert>[] = [
    SEVERITY_COLUMN,
    WHAT_COLUMN,
    { header: "开始", render: (alert) => <When ms={alert.opened_ms} nowMs={nowMs} /> },
  ];
  return (
    <Panel title="运维告警" meta={delivery(ops)}>
      {troubles(ops).map(({ tone, text }) => (
        <p key={text} className={`notice notice--${tone}`} role={tone === "error" ? "alert" : "status"}>
          {text}
        </p>
      ))}
      {ops.open.length === 0 ? (
        <StateView kind="empty" title="没有进行中的告警" />
      ) : (
        <DataTable caption="进行中的告警" columns={columns} rows={ops.open} rowKey={rowKey} />
      )}
    </Panel>
  );
}

function heldText({ opened_ms, resolved_ms }: OpsAlert): string {
  return resolved_ms === null ? "" : fmtCadence(Math.round((resolved_ms - opened_ms) / MS));
}

const HISTORY_COLUMNS: readonly Column<OpsAlert>[] = [
  SEVERITY_COLUMN,
  WHAT_COLUMN,
  { header: "开始", render: (alert) => <When ms={alert.opened_ms} /> },
  { header: "恢复", render: (alert) => <When ms={alert.resolved_ms} /> },
  { header: "持续", align: "right", render: heldText },
];

export function OpsHistoryPanel({ recent }: Pick<Ops, "recent">) {
  return (
    <Panel title="最近恢复的告警" meta="最多 50 条">
      {recent === null ? (
        <StateView kind="error" title="告警记录读不出来，详见中继日志" />
      ) : recent.length === 0 ? (
        <StateView kind="empty" title="还没有恢复过的告警" />
      ) : (
        <DataTable caption="最近恢复的告警" columns={HISTORY_COLUMNS} rows={recent} rowKey={rowKey} />
      )}
    </Panel>
  );
}
