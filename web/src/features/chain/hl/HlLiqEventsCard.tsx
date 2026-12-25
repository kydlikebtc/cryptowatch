import { useState } from "react";

import { useNow } from "../../../app/hooks.ts";
import { Num } from "../../../components/Num.tsx";
import { APP_CONFIG } from "../../../config.ts";
import type { HlLiqEvent, HlPositionsBlock } from "../../../contract/index.ts";
import { fmtAge, fmtDateTime, fmtPct, fmtUsdM, toneOf } from "../../../lib/format.ts";
import { fmtBtc, fmtLevel, fmtUsdMSigned } from "../../../lib/formatMarket.ts";
import { BlockPanel } from "../../terminal/BlockPanel.tsx";
import { CHAIN_CONFIG } from "../chainConfig.ts";
import { EvidenceLine } from "../shared/Evidence.tsx";
import { MoreButton } from "../shared/MoreButton.tsx";
import { SideTag } from "../shared/SideTag.tsx";
import { SIDE_TEXT } from "../text.ts";
import { liqMethodText } from "./hlModel.ts";

function LiqEventItem({ event, nowMs }: { readonly event: HlLiqEvent; readonly nowMs: number }) {
  return (
    <li className="hliq" data-testid="hl-liq-event">
      <div className="hliq__head">
        <SideTag side={event.side} />
        <strong>{SIDE_TEXT[event.side]}被强平</strong>
        <span className="num hliq__ntl">{fmtUsdM(event.ntl_usd_m)}</span>
        <time
          className="smove__time"
          dateTime={new Date(event.ts_ms).toISOString()}
          title={`发现于 ${fmtDateTime(event.ts_ms)}，实际强平更早`}
        >
          {fmtAge(nowMs - event.ts_ms)}
        </time>
      </div>
      <dl className="smove__kv smove__kv--six">
        <div>
          <dt>价格</dt>
          <dd className="num">{fmtLevel(event.price)}</dd>
        </div>
        <div>
          <dt>数量</dt>
          <dd className="num">{fmtBtc(event.size_btc)} BTC</dd>
        </div>
        <div>
          <dt>方式</dt>
          <dd>{liqMethodText(event.method)}</dd>
        </div>
        <div>
          <dt>已实现盈亏</dt>
          <dd>
            <Num tone={toneOf(event.closed_pnl_usd)}>
              {fmtUsdMSigned(event.closed_pnl_usd === null ? null : event.closed_pnl_usd / 1_000_000)}
            </Num>
          </dd>
        </div>
        <div title="|已实现盈亏| ÷ 强平前的账户价值，可能超过 100%">
          <dt>占强平前账户</dt>
          <dd className="num">{fmtPct(event.damage_pct, { digits: 0, signed: false })}</dd>
        </div>
        <div>
          <dt>地址</dt>
          <dd className="num">{event.addr_short}</dd>
        </div>
      </dl>
    </li>
  );
}

function LiqEventsBody({ block }: { readonly block: HlPositionsBlock }) {
  const nowMs = useNow(APP_CONFIG.health.tickMs);
  const [expanded, setExpanded] = useState(false);
  const events = block.liq_events;
  const collapsed = CHAIN_CONFIG.collapsed.liqEvents;
  return (
    <div className="cstack">
      <EvidenceLine kind="measured">只含被追踪、且成交明细里带强平标记的地址，不是全市场强平</EvidenceLine>
      {events.length === 0 ? (
        <p className="tone-na">近期没有已确认的大户强平</p>
      ) : (
        <ul className="smoves" aria-label="大户强平">
          {(expanded ? events : events.slice(0, collapsed)).map((event) => (
            <LiqEventItem key={event.id} event={event} nowMs={nowMs} />
          ))}
        </ul>
      )}
      <MoreButton
        total={events.length}
        collapsed={collapsed}
        expanded={expanded}
        unit="条强平"
        onToggle={() => {
          setExpanded(!expanded);
        }}
      />
    </div>
  );
}

/** HL 大户强平：被追踪地址里已确认的强平。订阅 hl_positions 块。 */
export function HlLiqEventsCard() {
  return (
    <BlockPanel
      name="hl_positions"
      card="hlPositions"
      title="HL 大户强平 · 实测"
      className="panel--chain"
      note={(block) =>
        `Hyperliquid 没有公开的全市场强平推送，这里只列能核实的；只是主动平仓的不算强平。时间是发现时刻：平时比实际晚几秒到十几分钟，服务休眠或断线之后可能晚几小时。识别门槛为自定基线（${block.rule_version}）。`
      }
    >
      {(block) => <LiqEventsBody block={block} />}
    </BlockPanel>
  );
}
