import { useState } from "react";

import { ExchangeTag, StageBadge } from "../../components/badges.tsx";
import { Num, Pct } from "../../components/Num.tsx";
import { StateView } from "../../components/StateView.tsx";
import { APP_CONFIG } from "../../config.ts";
import { OUTCOME_WINDOWS } from "../../contract/index.ts";
import type { Outcome, SignalRow, SqueezeBlock, StageCode, StageStat } from "../../contract/index.ts";
import { fmtDateTime, fmtPct, fmtPrice } from "../../lib/format.ts";

type StageLabeler = (code: StageCode) => string;

function StatsTable({ stats, label, days }: { readonly stats: readonly StageStat[]; readonly label: StageLabeler; readonly days: number }) {
  return (
    <div className="tblwrap">
      <table className="tbl" aria-label={`近 ${days} 日阶段统计`}>
        <thead>
          <tr>
            <th scope="col" className="tbl__th tbl__th--left">阶段</th>
            <th scope="col" className="tbl__th tbl__th--right">信号数</th>
            <th scope="col" className="tbl__th tbl__th--right" title="已回填 24h 结果的信号数">24h 样本</th>
            <th scope="col" className="tbl__th tbl__th--right" title="24h 收益 > 0 的占比">24h 胜率</th>
            <th scope="col" className="tbl__th tbl__th--right">平均收益</th>
            <th scope="col" className="tbl__th tbl__th--right" title="窗口内最大有利波动的平均值">平均 MFE</th>
            <th scope="col" className="tbl__th tbl__th--right" title="窗口内最大不利波动的平均值">平均 MAE</th>
          </tr>
        </thead>
        <tbody>
          {stats.map((stat) => (
            <tr key={stat.stage_code} className="tbl__row">
              <th scope="row" className="tbl__td tbl__td--left">
                <StageBadge code={stat.stage_code} label={label(stat.stage_code)} />
              </th>
              <td className="tbl__td tbl__td--right"><Num>{stat.count}</Num></td>
              <td className="tbl__td tbl__td--right"><Num>{stat.sample_24h}</Num></td>
              <td className="tbl__td tbl__td--right"><Pct value={stat.win_rate_24h_pct} digits={1} signed={false} plain /></td>
              <td className="tbl__td tbl__td--right"><Pct value={stat.avg_ret_24h_pct} /></td>
              <td className="tbl__td tbl__td--right"><Pct value={stat.avg_mfe_24h_pct} /></td>
              <td className="tbl__td tbl__td--right"><Pct value={stat.avg_mae_24h_pct} /></td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function OutcomeCell({ outcome }: { readonly outcome: Outcome | null }) {
  if (outcome === null) {
    return (
      <td className="tbl__td tbl__td--right">
        <span className="pending">待回填</span>
      </td>
    );
  }
  return (
    <td className="tbl__td tbl__td--right outcome" title={`回填于 ${fmtDateTime(outcome.filled_ms)}`}>
      <Pct value={outcome.ret_pct} />
      <span className="outcome__range num">
        {fmtPct(outcome.mfe_pct, { digits: 1 })} / {fmtPct(outcome.mae_pct, { digits: 1 })}
      </span>
    </td>
  );
}

function SignalsTable({ signals, label }: { readonly signals: readonly SignalRow[]; readonly label: StageLabeler }) {
  return (
    <div className="tblwrap">
      <table className="tbl" aria-label="信号列表">
        <thead>
          <tr>
            <th scope="col" className="tbl__th tbl__th--left tbl__sticky">标的</th>
            <th scope="col" className="tbl__th tbl__th--left">触发时间</th>
            <th scope="col" className="tbl__th tbl__th--left">阶段</th>
            <th scope="col" className="tbl__th tbl__th--right">分</th>
            <th scope="col" className="tbl__th tbl__th--right">触发价</th>
            {OUTCOME_WINDOWS.map((window) => (
              <th key={window} scope="col" className="tbl__th tbl__th--right" title="收益（最大有利 / 最大不利），做多视角">
                +{window}
              </th>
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
              <td className="tbl__td tbl__td--left">
                <StageBadge code={signal.stage_code} label={label(signal.stage_code)} compact />
              </td>
              <td className="tbl__td tbl__td--right"><Num>{signal.score}</Num></td>
              <td className="tbl__td tbl__td--right"><Num>{fmtPrice(signal.price)}</Num></td>
              {OUTCOME_WINDOWS.map((window) => (
                <OutcomeCell key={window} outcome={signal.outcomes[window]} />
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** 「信号归因」标签页：阶段统计 + 信号列表。 */
export function SignalsTab({ block }: { readonly block: SqueezeBlock }) {
  const pageSize = APP_CONFIG.squeeze.signalPageSize;
  const [showAll, setShowAll] = useState(false);
  const label: StageLabeler = (code) =>
    block.rules.stages.find((stage) => stage.code === code)?.label ?? code;
  const { signals, stage_stats: stats } = block;
  if (signals.length === 0 && stats.length === 0) {
    return <StateView kind="empty" title="暂无信号记录" detail="标的进入非观察阶段时会记录一条信号。" />;
  }
  const visible = showAll ? signals : signals.slice(0, pageSize);
  return (
    <div className="stack">
      <p className="note">
        信号在触发时冻结快照，之后只用已收盘的 15 分钟 K 线统计收益（做多视角）。历史统计不代表未来表现，
        这是一个筛选器，不是跟单信号。
      </p>
      <StatsTable stats={stats} label={label} days={block.rules.signals.stats_days} />
      <SignalsTable signals={visible} label={label} />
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
