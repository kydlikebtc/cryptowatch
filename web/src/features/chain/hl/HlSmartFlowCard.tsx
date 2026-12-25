import { useState } from "react";

import { useNow } from "../../../app/hooks.ts";
import { APP_CONFIG } from "../../../config.ts";
import type { HlPositionsBlock } from "../../../contract/index.ts";
import { BlockPanel } from "../../terminal/BlockPanel.tsx";
import { fmtCountdown } from "../../terminal/macro/macroModel.ts";
import { CHAIN_CONFIG } from "../chainConfig.ts";
import { EvidenceLine } from "../shared/Evidence.tsx";
import { MoreButton } from "../shared/MoreButton.tsx";
import { GroupFlows } from "./GroupFlows.tsx";
import { SmartMove } from "./SmartMove.tsx";
import { TagGroups } from "./TagGroups.tsx";

/** 服务端只下发最近几十条：不写最早一条在多久前，会以为这就是一整天的动向。写到分钟：跨度常常只有一两个小时。 */
function FlowSpan({ events, nowMs }: { readonly events: HlPositionsBlock["smart_events"]; readonly nowMs: number }) {
  if (events.length === 0) return null;
  const oldestMs = Math.min(...events.map((event) => event.ts_ms));
  return (
    <p className="chint">
      最近 {events.length} 条，最早一条在 {fmtCountdown(nowMs - oldestMs)}前
    </p>
  );
}

function SmartFlowBody({ block }: { readonly block: HlPositionsBlock }) {
  const nowMs = useNow(APP_CONFIG.health.tickMs);
  const [expanded, setExpanded] = useState(false);
  const events = block.smart_events;
  const collapsed = CHAIN_CONFIG.collapsed.smartEvents;
  return (
    <div className="cstack">
      <EvidenceLine kind="measured">
        成交与仓位是实测；
        <span className="ptag ptag--delayed">实验规则</span> 「常盈利 / 常亏损 / 做市类」是按历史战绩自动划分的标签，门槛仍在试验
      </EvidenceLine>
      <TagGroups groups={block.tags} />
      <p className="chint">只统计已追踪的地址，不是全市场。「鲸」只看仓位大小，与其他标签有重叠，各行不能相加。</p>
      <GroupFlows groups={block.tags} symbol={block.symbol} />
      <p className="chint">
        「加减仓」是这些地址自己买卖（含被强平）；「追踪范围」是新纳入追踪、标签变化或太久没刷新而不再计入带来的，不是谁买卖了，说不清时刻的变化也归在这里。数据没攒满整个窗口、或窗口起点没人看着时写「未知」。
      </p>
      <FlowSpan events={events} nowMs={nowMs} />
      {events.length === 0 ? (
        <p className="tone-na">近期没有带标签地址或鲸的大额动作</p>
      ) : (
        <ul className="smoves" aria-label="动向事件">
          {(expanded ? events : events.slice(0, collapsed)).map((event) => (
            <SmartMove key={event.id} event={event} nowMs={nowMs} />
          ))}
        </ul>
      )}
      <MoreButton
        total={events.length}
        collapsed={collapsed}
        expanded={expanded}
        unit="条动向"
        onToggle={() => {
          setExpanded(!expanded);
        }}
      />
    </div>
  );
}

/** HL 聪明钱动向：各群体当前持仓与净变化，以及带标签地址与鲸的开 / 加 / 减 / 平 / 反手。订阅 hl_positions 块。 */
export function HlSmartFlowCard() {
  return (
    <BlockPanel
      name="hl_positions"
      card="hlSmartFlow"
      title="HL 聪明钱动向 · 实测"
      className="panel--chain"
      note={(block) =>
        `标签门槛为自定基线 · 实验规则（${block.profile_rule_version}），按近 30 天全部永续的已平回合统计；历史战绩不代表将来。▲ 为买入方向（开多、加多、减空、平空），▼ 为卖出方向。只覆盖被追踪的地址，规则 ${block.rule_version}。`
      }
    >
      {(block) => <SmartFlowBody block={block} />}
    </BlockPanel>
  );
}
