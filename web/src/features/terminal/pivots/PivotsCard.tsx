import { useNow } from "../../../app/hooks.ts";
import { Pct } from "../../../components/Num.tsx";
import { APP_CONFIG } from "../../../config.ts";
import type { PendingPivot, PivotLevel, PivotPoint, Suspected } from "../../../contract/index.ts";
import { fmtAge, fmtDateTime, fmtRatio } from "../../../lib/format.ts";
import { ACCUMULATING, fmtLevel } from "../../../lib/formatMarket.ts";
import { BlockPanel } from "../BlockPanel.tsx";
import { KIND_TEXT, LEVEL_TEXT, TIMEFRAME_TEXT, confirmedLatestFirst, pendingProgress } from "./pivotsModel.ts";

function ConfirmedItem({ point, nowMs }: { readonly point: PivotPoint; readonly nowMs: number }) {
  return (
    <li className={`pv__item pv__item--${point.kind}`}>
      <span className="pv__kind">{KIND_TEXT[point.kind]}</span>
      <span className="pv__px num">{fmtLevel(point.price)}</span>
      <span className="pv__swing" title="上一段（上一个拐点到这个拐点）的幅度">
        <Pct value={point.swing_pct} />
      </span>
      <span className="pv__atr num tone-na">
        {point.swing_atr === null ? "" : `${fmtRatio(point.swing_atr)} × ATR`}
      </span>
      <span className="pv__when">
        <span className="num">{fmtDateTime(point.confirmed_ms)}</span> 确认 · {fmtAge(nowMs - point.confirmed_ms)}
      </span>
    </li>
  );
}

interface PendingProps {
  readonly pending: PendingPivot | null;
  readonly level: PivotLevel["level"];
  readonly timeframe: PivotLevel["timeframe"];
}

function Pending({ pending, level, timeframe }: PendingProps) {
  if (pending === null) {
    return (
      <p className="pv__pending tone-na" data-testid={`pivot-pending-${level}`}>
        暂无未确认的极值
      </p>
    );
  }
  const progress = pendingProgress(pending);
  return (
    <div className={`pv__pending pv__pending--${pending.kind}`} data-testid={`pivot-pending-${level}`}>
      <div className="pv__pendhead">
        <span className="ptag ptag--soon">未确认{KIND_TEXT[pending.kind]}</span>
        <strong className="num">{fmtLevel(pending.price)}</strong>
        <span
          className="pv__when"
          data-testid="pivot-pending-when"
          title={`极值所在那根 ${TIMEFRAME_TEXT[timeframe]} K 线的开盘时刻，不是极值出现的时刻`}
        >
          所在 K 线 <span className="num">{fmtDateTime(pending.ms)}</span> 起
        </span>
      </div>
      <svg className="pv__bar" viewBox="0 0 100 6" preserveAspectRatio="none" role="img" aria-label={progress.text}>
        <rect className="pv__bartrack" x={0} y={0} width={100} height={6} />
        <rect className="pv__barfill" x={0} y={0} width={progress.pct} height={6} />
      </svg>
      <span className="pv__pendtext">{progress.text}</span>
    </div>
  );
}

function LevelView({ level, nowMs }: { readonly level: PivotLevel; readonly nowMs: number }) {
  const name = LEVEL_TEXT[level.level];
  return (
    <div className={`pv pv--${level.level}`} role="group" aria-label={`${name}拐点`}>
      <div className="pv__head">
        <strong className="pv__name">{name}</strong>
        <span className="pv__meta">
          {TIMEFRAME_TEXT[level.timeframe]} · 回撤 {fmtRatio(level.n, 1)} × ATR 确认 · 波动单位{" "}
          <span className="num">{level.unit_usd === null ? ACCUMULATING : fmtLevel(level.unit_usd)}</span>
        </span>
      </div>
      <Pending pending={level.pending} level={level.level} timeframe={level.timeframe} />
      {level.confirmed.length === 0 ? (
        <p className="tone-na">还没有已确认的拐点</p>
      ) : (
        <ol className="pv__list" aria-label="已确认拐点">
          {confirmedLatestFirst(level.confirmed).map((point) => (
            <ConfirmedItem key={`${point.kind}:${point.extreme_ms}`} point={point} nowMs={nowMs} />
          ))}
        </ol>
      )}
    </div>
  );
}

/** 疑似拐点（提前预警）模型还没做：明确标出期次，而不是留一块空白。 */
function SuspectedRow({ suspected }: { readonly suspected: Suspected }) {
  return (
    <p className="pvs__suspected" data-testid="pivot-suspected">
      <span>疑似拐点（提前预警）</span>
      {suspected.available ? (
        <span className="ptag">已启用</span>
      ) : (
        <span className="ptag ptag--soon">{suspected.reason ?? "暂不可用"}</span>
      )}
      {suspected.available ? null : <span className="tone-na">本期只给已确认的拐点与未确认极值的进度。</span>}
    </p>
  );
}

/** 三级拐点卡：小 / 中 / 大三个级别的已确认拐点与未确认极值。订阅 pivots 块。 */
export function PivotsCard() {
  const nowMs = useNow(APP_CONFIG.health.tickMs);
  return (
    <BlockPanel
      name="pivots"
      title="三级拐点"
      className="panel--pivots"
      note={(block) =>
        `拐点按「自极值回撤达到 N 倍 ATR14」确认，各级别的周期与倍数为自定基线（${block.rule_version}），只用已收盘 K 线；百分比是上一段（上一个拐点到这个拐点）的幅度。未确认极值旁的时间是它所在那根 K 线的开盘时刻；确认一个拐点后，下一段的候选极值只在它之后的 K 线里找（含影线）；确认与极值落在同一根 K 线时，从这根的收盘价起算。`
      }
    >
      {(block) => (
        <div className="pvs">
          <div className="pvs__levels">
            {block.levels.map((level) => (
              <LevelView key={level.level} level={level} nowMs={nowMs} />
            ))}
          </div>
          <SuspectedRow suspected={block.suspected} />
        </div>
      )}
    </BlockPanel>
  );
}
