import { StageBadge } from "../../components/badges.tsx";
import { HintTh } from "../../components/HintTh.tsx";
import { Num, Pct } from "../../components/Num.tsx";
import type { SqueezeBlock, StageStat } from "../../contract/index.ts";
import { SAMPLE_GATES } from "../sentinel-stats/statsModel.ts";
import { stageLabel } from "./stageLabel.ts";

/** 24h 的四个统计值。旧快照自己不设门槛，一两次也给百分数，要在这里拦下；没有样本时值本来就是空的。 */
function StatCells({ stat }: { readonly stat: StageStat }) {
  const thin = stat.sample_24h > 0 && stat.sample_24h < SAMPLE_GATES.minN;
  const shown = (value: number | null): number | null => (thin ? null : value);
  return (
    <>
      <td className="tbl__td tbl__td--right">
        {thin ? (
          <span className="pending">样本不足</span>
        ) : (
          <Pct value={stat.win_rate_24h_pct} digits={1} signed={false} plain />
        )}
      </td>
      <td className="tbl__td tbl__td--right"><Pct value={shown(stat.avg_ret_24h_pct)} /></td>
      <td className="tbl__td tbl__td--right"><Pct value={shown(stat.avg_mfe_24h_pct)} /></td>
      <td className="tbl__td tbl__td--right"><Pct value={shown(stat.avg_mae_24h_pct)} /></td>
    </>
  );
}

const NOTE =
  `旧快照只有 24 小时一个窗口，也没有胜率区间；` +
  `24h 样本不满 ${SAMPLE_GATES.minN} 次只写次数，不满 ${SAMPLE_GATES.okN} 次置信度低。`;

/** 旧快照（squeeze-1.0）的阶段统计：只有 24 小时一个窗口。数字照当时的，样本门槛用现行的。 */
export function LegacyStageStats({ block }: { readonly block: SqueezeBlock }) {
  return (
    <section className="stageperf" aria-label="阶段统计">
      <div className="tblwrap">
        <table className="tbl" aria-label={`近 ${block.rules.signals.stats_days} 日阶段统计`}>
          <thead>
            <tr>
              <th scope="col" className="tbl__th tbl__th--left">阶段</th>
              <th scope="col" className="tbl__th tbl__th--right">信号数</th>
              <HintTh scope="col" className="tbl__th tbl__th--right" hint="已回填 24h 结果的信号数">24h 样本</HintTh>
              <HintTh scope="col" className="tbl__th tbl__th--right" hint="24h 收益 > 0 的占比">24h 胜率</HintTh>
              <th scope="col" className="tbl__th tbl__th--right">平均收益</th>
              <HintTh scope="col" className="tbl__th tbl__th--right" hint="窗口内最大有利波动的平均值">平均 MFE</HintTh>
              <HintTh scope="col" className="tbl__th tbl__th--right" hint="窗口内最大不利波动的平均值">平均 MAE</HintTh>
            </tr>
          </thead>
          <tbody>
            {block.stage_stats.map((stat) => (
              <tr key={stat.stage_code} className="tbl__row">
                <th scope="row" className="tbl__td tbl__td--left">
                  <StageBadge code={stat.stage_code} label={stageLabel(block.rules, stat.stage_code)} />
                </th>
                <td className="tbl__td tbl__td--right"><Num>{stat.count}</Num></td>
                <td className="tbl__td tbl__td--right"><Num>{stat.sample_24h}</Num></td>
                <StatCells stat={stat} />
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="panel__note">{NOTE}</p>
    </section>
  );
}
