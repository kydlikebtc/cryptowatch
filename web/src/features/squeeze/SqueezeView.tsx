import { useState } from "react";

import { useNow } from "../../app/hooks.ts";
import { Panel } from "../../components/Panel.tsx";
import { Tabs } from "../../components/Tabs.tsx";
import { APP_CONFIG } from "../../config.ts";
import type { SqueezeEnvelope } from "../../contract/index.ts";
import { fmtAge, fmtTime } from "../../lib/format.ts";
import { ReplayEntry } from "../replay/ReplayEntry.tsx";
import { CandidateBoard } from "./CandidateBoard.tsx";
import { DualPanel } from "./DualPanel.tsx";
import { KpiStrip } from "./KpiStrip.tsx";
import { RankPanels } from "./RankPanels.tsx";
import { RulesTab } from "./RulesTab.tsx";
import { SignalsTab } from "./SignalsTab.tsx";

type TabKey = "signals" | "rules";

function RunErrors({ errors }: { readonly errors: readonly string[] }) {
  if (errors.length === 0) return null;
  return (
    <details className="runerrors">
      <summary>本轮 {errors.length} 条采集错误</summary>
      <ul>
        {errors.map((error) => (
          <li key={error}>{error}</li>
        ))}
      </ul>
    </details>
  );
}

function PageHeader({ envelope }: { readonly envelope: SqueezeEnvelope }) {
  const nowMs = useNow(APP_CONFIG.health.tickMs);
  const { run } = envelope.payload;
  return (
    <div className="pagehead" data-testid="squeeze-header">
      <div>
        <h1 className="pagehead__title">妖币雷达</h1>
        <p className="pagehead__sub">{APP_CONFIG.productTagline}</p>
      </div>
      <dl className="pagehead__meta">
        <div>
          <dt>规则</dt>
          <dd className="num">{run.rule_version}</dd>
        </div>
        <div>
          <dt>更新</dt>
          <dd className="num">
            {fmtTime(envelope.generated_ms)}（{fmtAge(nowMs - envelope.generated_ms)}）
          </dd>
        </div>
        <div>
          <dt>节奏</dt>
          <dd className="num">每 {Math.round(envelope.cadence_s / 60)} 分钟</dd>
        </div>
        <div>
          <dt>轮次</dt>
          <dd className="num">{run.id}</dd>
        </div>
      </dl>
      <ReplayEntry />
      <RunErrors errors={run.errors} />
    </div>
  );
}

/** 妖币页的全部分区（数据已就绪时）。 */
export function SqueezeView({ envelope }: { readonly envelope: SqueezeEnvelope }) {
  const [tab, setTab] = useState<TabKey>("signals");
  const block = envelope.payload;
  return (
    <div className="page">
      <PageHeader envelope={envelope} />
      <KpiStrip block={block} />
      <CandidateBoard block={block} />
      <DualPanel rows={block.dual} />
      <RankPanels block={block} />
      <Panel title="复盘与规则" className="panel--tabs">
        <Tabs<TabKey>
          label="复盘与规则"
          active={tab}
          onChange={setTab}
          items={[
            { key: "signals", label: "信号归因", badge: String(block.signals.length) },
            { key: "rules", label: "6 因子逻辑" },
          ]}
        >
          {tab === "signals" ? <SignalsTab block={block} /> : <RulesTab rules={block.rules} />}
        </Tabs>
      </Panel>
    </div>
  );
}
