import { Pct } from "../../../components/Num.tsx";
import type { BatchItem } from "../../../contract/index.ts";
import { fmtAge, fmtDateTime } from "../../../lib/format.ts";
import { fmtLevel } from "../../../lib/formatMarket.ts";
import { MeterBar } from "../shared/Bars.tsx";
import { SideTag } from "../shared/SideTag.tsx";
import { BATCH_SIDE_TEXT, CONFIDENCE_TEXT, STATUS_TONE, batchSizeText, retainedText, statusDetail } from "./cexModel.ts";

function Marks({ item }: { readonly item: BatchItem }) {
  if (!item.cross_venue && item.hl_resonance !== true) return null;
  return (
    <span className="cbatch__marks">
      {item.cross_venue ? (
        <span className="ptag" title="同一小时另有交易所出现同方向的批次">
          跨所
        </span>
      ) : null}
      {item.hl_resonance === true ? (
        <span className="ptag ptag--hot" title="成本区与 Hyperliquid 同方向的头部成本带重叠一半以上">
          HL 共振
        </span>
      ) : null}
    </span>
  );
}

function Retained({ item }: { readonly item: BatchItem }) {
  const retained = retainedText(item);
  return (
    <div className="cbatch__retain">
      <span className="tone-na">估算留存</span>
      <MeterBar
        pct={item.retained_pct ?? 0}
        label={`估算留存 ${retained.value}`}
        tone={item.side === "unknown" ? "neutral" : item.side}
        hatched
      />
      <span className="num">{retained.value}</span>
      {retained.method === null ? null : (
        <span className="tone-na" title="方向不明，或减仓时缺主动买卖量：按之后的 OI 净变化估算，偏粗">
          {retained.method}
        </span>
      )}
    </div>
  );
}

function CostFacts({ item }: { readonly item: BatchItem }) {
  return (
    <dl className="cbatch__kv">
      <div title={`整小时高低点 ${fmtLevel(item.range_lo)} – ${fmtLevel(item.range_hi)}`}>
        <dt>估算成本区</dt>
        <dd className="num">
          {fmtLevel(item.cost_lo)} – {fmtLevel(item.cost_hi)}
        </dd>
      </div>
      <div>
        <dt>中值</dt>
        <dd className="num">{fmtLevel(item.cost_mid)}</dd>
      </div>
      <div title="现价相对成本中值；方向不明的不给">
        <dt>盈亏</dt>
        <dd>
          <Pct value={item.pnl_pct} />
        </dd>
      </div>
      <div title="主动净量占成交量的比例分档：越高，方向越可信">
        <dt>置信度</dt>
        <dd>{CONFIDENCE_TEXT[item.confidence]}</dd>
      </div>
    </dl>
  );
}

/** 一个估算批次：方向、规模（下限）、成本区、留存、盈亏、状态与持续时间、置信度与跨所 / 共振标记。 */
export function BatchItemView({ item, nowMs }: { readonly item: BatchItem; readonly nowMs: number }) {
  const size = batchSizeText(item);
  return (
    <li className="cbatch" data-testid="cex-batch">
      <div className="cbatch__head">
        <SideTag side={item.side} />
        <strong title={BATCH_SIDE_TEXT[item.side]}>{size.btc}</strong>
        <span className="num tone-na">{size.usd}</span>
        <time
          className="smove__time"
          dateTime={new Date(item.first_ms).toISOString()}
          title={`首小时 ${fmtDateTime(item.first_ms)}，合并 ${item.hours} 个显著小时`}
        >
          {fmtAge(nowMs - item.first_ms)}
        </time>
      </div>
      <div className="cbatch__status">
        <span className={`ftone ftone--${STATUS_TONE[item.status]}`}>{item.status_label}</span>
        <span className="tone-na">{statusDetail(item, nowMs)}</span>
        <Marks item={item} />
      </div>
      <Retained item={item} />
      <CostFacts item={item} />
    </li>
  );
}
