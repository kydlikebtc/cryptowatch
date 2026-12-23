import { Chip } from "../../../../src/components/badges.tsx";
import type { ChipProps } from "../../../../src/components/badges.tsx";
import { Panel } from "../../../../src/components/Panel.tsx";
import { APP_CONFIG } from "../../../../src/config.ts";
import { ageLevel } from "../../../../src/features/health/health.ts";
import type { AgeLevel } from "../../../../src/features/health/health.ts";
import { DASH, fmtRatio } from "../../../../src/lib/format.ts";
import type { Health, HealthBlock } from "../../api/schemas.ts";
import { DataTable } from "../../components/DataTable.tsx";
import type { Column } from "../../components/DataTable.tsx";
import { When } from "../../components/When.tsx";
import { fmtBytes, fmtCadence } from "../../lib/format.ts";

const HASH_CHARS = 10;

interface LevelView {
  readonly text: string;
  readonly tone: NonNullable<ChipProps["tone"]>;
}

const LEVELS: Readonly<Record<AgeLevel, LevelView>> = {
  fresh: { text: "正常", tone: "accent" },
  delayed: { text: "延迟", tone: "warn" },
  stale: { text: "过期", tone: "warn" },
};

/** 分级口径与用户页面顶部的告警完全一致，后台说「过期」时用户看到的也是「过期」。 */
function LevelChip({ block, nowMs }: { readonly block: HealthBlock; readonly nowMs: number }) {
  if (block.generated_ms === null) return <Chip tone="warn">未收到</Chip>;
  const level = ageLevel(block.generated_ms, block.cadence_s, nowMs, APP_CONFIG.health);
  return <Chip tone={LEVELS[level].tone}>{LEVELS[level].text}</Chip>;
}

function columns(nowMs: number): readonly Column<HealthBlock>[] {
  return [
    { header: "块", render: (block) => <span className="num">{block.name}</span> },
    { header: "状态", render: (block) => <LevelChip block={block} nowMs={nowMs} /> },
    { header: "生成", render: (block) => <When ms={block.generated_ms} nowMs={nowMs} /> },
    { header: "接收", render: (block) => <When ms={block.received_ms} /> },
    { header: "周期", align: "right", render: (block) => fmtCadence(block.cadence_s) },
    {
      header: "延迟 / 周期",
      align: "right",
      render: ({ lag_ratio }) => (
        <span className="num">{lag_ratio === null ? DASH : `${fmtRatio(lag_ratio, 1)}×`}</span>
      ),
    },
    { header: "大小", align: "right", render: (block) => <span className="num">{fmtBytes(block.bytes)}</span> },
    {
      header: "内容哈希",
      render: ({ content_hash }) => (
        <span className="num" title={content_hash ?? undefined}>
          {content_hash?.slice(0, HASH_CHARS) ?? DASH}
        </span>
      ),
    },
    { header: "契约版本", render: (block) => <span className="num">{block.schema_version ?? DASH}</span> },
  ];
}

export function BlocksPanel({ health }: { readonly health: Health }) {
  return (
    <Panel title="数据块" meta="中继重启后，接收时刻显示的是重启时刻">
      <DataTable
        caption="数据块"
        columns={columns(health.now_ms)}
        rows={health.blocks}
        rowKey={(block) => block.name}
      />
    </Panel>
  );
}
