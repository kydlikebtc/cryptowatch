import { useState } from "react";

import { useNow } from "../../app/hooks.ts";
import { ExchangeTag, StageBadge } from "../../components/badges.tsx";
import { HintTh } from "../../components/HintTh.tsx";
import { Num, Pct } from "../../components/Num.tsx";
import { StateView } from "../../components/StateView.tsx";
import { APP_CONFIG } from "../../config.ts";
import { OUTCOME_WINDOWS } from "../../contract/index.ts";
import type { SignalRow, SqueezeBlock, SqueezeRules } from "../../contract/index.ts";
import { fmtDateTime, fmtPct, fmtPrice } from "../../lib/format.ts";
import { outcomeBenchmark } from "./benchmark.ts";
import { BenchmarkLines } from "./BenchmarkLines.tsx";
import { LegacyStageStats } from "./LegacyStageStats.tsx";
import { outcomeState } from "./outcomeState.ts";
import type { OutcomeState } from "./outcomeState.ts";
import { stageLabel } from "./stageLabel.ts";
import { hasPerf, hasSignalRecords } from "./stagePerf.ts";
import { StagePerfPanel } from "./StagePerfPanel.tsx";

type Unfilled = Exclude<OutcomeState, { readonly kind: "filled" }>;

/** 没有结果的三种原因：文字与悬停说明。旧快照不记放弃了哪些窗口，到期的只能说还没有结果。 */
function unfilledText(state: Unfilled, giveUpsKnown: boolean): { readonly text: string; readonly title: string } {
  switch (state.kind) {
    case "not_due":
      return { text: "未到期", title: `${fmtDateTime(state.dueMs)} 之后回填` };
    case "given_up":
      return { text: "无法回填", title: "超过期限仍没有完整的 K 线，不会再补" };
    case "pending":
      return {
        text: "待回填",
        title: giveUpsKnown
          ? "窗口已走完，正在等完整的 K 线"
          : "窗口已走完，还没有结果；旧快照没有记录是否已放弃回填",
      };
  }
}

function OutcomeCell({ state, giveUpsKnown }: { readonly state: OutcomeState; readonly giveUpsKnown: boolean }) {
  if (state.kind !== "filled") {
    const { text, title } = unfilledText(state, giveUpsKnown);
    return (
      <td className="tbl__td tbl__td--right">
        <span className="pending" title={title}>
          {text}
        </span>
      </td>
    );
  }
  const { outcome } = state;
  return (
    <td className="tbl__td tbl__td--right outcome" title={`回填于 ${fmtDateTime(outcome.filled_ms)}`}>
      <Pct value={outcome.ret_pct} />
      <span className="outcome__range num">
        {fmtPct(outcome.mfe_pct, { digits: 1 })} / {fmtPct(outcome.mae_pct, { digits: 1 })}
      </span>
      <BenchmarkLines text={outcomeBenchmark(outcome)} />
    </td>
  );
}

/** 为空有三种可能，数据里分不开，所以不写「首次出现」。 */
const ORIGIN_UNKNOWN = "没有记录进入之前的阶段：第一次见到、中断太久后重新出现，或是旧规则记下的信号";

/** 从哪个阶段进来的；没有记录为 null。 */
function cameFrom({ stage_code: stage, prev_stage_code: prev }: SignalRow, rules: SqueezeRules): string | null {
  if (prev === null) return null;
  return prev === stage ? "中断后再次进入" : `由${stageLabel(rules, prev)}进入`;
}

function StageCell({ signal, rules }: { readonly signal: SignalRow; readonly rules: SqueezeRules }) {
  const from = cameFrom(signal, rules);
  return (
    <td className="tbl__td tbl__td--left outcome" title={from === null ? ORIGIN_UNKNOWN : undefined}>
      <StageBadge code={signal.stage_code} label={stageLabel(rules, signal.stage_code)} compact />
      {from === null ? null : <span className="outcome__range">{from}</span>}
    </td>
  );
}

interface SignalsTableProps {
  readonly signals: readonly SignalRow[];
  readonly rules: SqueezeRules;
  /** 快照记没记放弃回填的窗口（旧快照没有）。 */
  readonly giveUpsKnown: boolean;
}

function SignalsTable({ signals, rules, giveUpsKnown }: SignalsTableProps) {
  const nowMs = useNow(APP_CONFIG.health.tickMs);
  return (
    <div className="tblwrap">
      <table className="tbl" aria-label="信号列表">
        <thead>
          <tr>
            <th scope="col" className="tbl__th tbl__th--left tbl__sticky">标的</th>
            <th scope="col" className="tbl__th tbl__th--left">触发时间</th>
            <HintTh scope="col" className="tbl__th tbl__th--left" hint="触发时的阶段，以及从哪个阶段进来的">阶段</HintTh>
            <th scope="col" className="tbl__th tbl__th--right">分</th>
            <th scope="col" className="tbl__th tbl__th--right">触发价</th>
            {OUTCOME_WINDOWS.map((window) => (
              <HintTh key={window} scope="col" className="tbl__th tbl__th--right" hint="收益（最大有利 / 最大不利），做多视角；下面是与同一窗口里 BTC、同所等权收益的差">
                +{window}
              </HintTh>
            ))}
          </tr>
        </thead>
        <tbody>
          {signals.map((signal) => (
            <tr key={signal.id} className="tbl__row" data-testid="signal-row">
              <th scope="row" className="tbl__sticky symcell">
                <span className="symcell__sym">{signal.sym}</span>
                <ExchangeTag exchange={signal.exchange} />
              </th>
              <td className="tbl__td tbl__td--left"><Num>{fmtDateTime(signal.triggered_ms)}</Num></td>
              <StageCell signal={signal} rules={rules} />
              <td className="tbl__td tbl__td--right"><Num>{signal.score}</Num></td>
              <td className="tbl__td tbl__td--right"><Num>{fmtPrice(signal.price)}</Num></td>
              {OUTCOME_WINDOWS.map((window) => (
                <OutcomeCell
                  key={window}
                  state={outcomeState(signal, window, nowMs, rules.signals.settle_delay_min)}
                  giveUpsKnown={giveUpsKnown}
                />
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** 「信号归因」标签页：阶段表现 + 信号列表。 */
export function SignalsTab({ block }: { readonly block: SqueezeBlock }) {
  const pageSize = APP_CONFIG.squeeze.signalPageSize;
  const [showAll, setShowAll] = useState(false);
  const { signals, rules } = block;
  if (!hasSignalRecords(block)) {
    return <StateView kind="empty" title="暂无信号记录" detail="标的进入非观察阶段时会记录一条信号。" />;
  }
  const visible = showAll ? signals : signals.slice(0, pageSize);
  // 分窗口的表现与「放弃了哪些窗口」是同一版契约加的：有前者就说明这份快照会记后者。
  const current = hasPerf(block);
  return (
    <div className="stack">
      <p className="note">
        信号在触发时冻结快照，之后只用已收盘的 15 分钟 K 线统计收益（做多视角）。历史统计不代表未来表现，
        这是一个筛选器，不是跟单信号。
      </p>
      {current ? <StagePerfPanel block={block} /> : <LegacyStageStats block={block} />}
      <SignalsTable signals={visible} rules={rules} giveUpsKnown={current} />
      {signals.length > visible.length ? (
        <button
          type="button"
          className="btn"
          onClick={() => {
            setShowAll(true);
          }}
        >
          显示全部 {signals.length} 条
        </button>
      ) : null}
    </div>
  );
}
