import { useId, useState } from "react";

import { Drawer } from "../../components/Drawer.tsx";
import { STATS_PERIODS } from "../../contract/index.ts";
import type { SentinelStatsBlock, StatsPeriod, StatsRow, StatsSource } from "../../contract/index.ts";
import { fmtAge } from "../../lib/format.ts";
import { dirText } from "../terminal/dir.ts";
import { SEVERITY_TEXT } from "../terminal/sentinels/sentinelModel.ts";
import { PERIOD_LABEL, SAMPLE_GATES, ageText, baselineTable, defaultPeriod, hasBaseline, statsTable } from "./statsModel.ts";
import type { StatsKey } from "./statsModel.ts";
import { StatsTable } from "./StatsTable.tsx";
import type { RuleStatsView } from "./useRuleStats.ts";

const SOURCES: readonly { readonly id: StatsSource; readonly label: string; readonly note: string }[] = [
  { id: "live", label: "线上", note: "规则上线后真实触发的事件。" },
  {
    id: "replay",
    label: "回放",
    note: "样本内：用现行规则在历史数据上重放出来的事件（含服务重启时重建的）。规则是看着这段历史调出来的，不能当作线上表现，也不与线上相加。",
  },
];

interface PeriodSwitchProps {
  readonly value: StatsPeriod;
  readonly onChange: (value: StatsPeriod) => void;
}

function PeriodSwitch({ value, onChange }: PeriodSwitchProps) {
  const name = useId();
  return (
    <fieldset className="seg seg--mini">
      <legend className="sr-only">统计周期</legend>
      {STATS_PERIODS.map((period) => (
        <label key={period} className="seg__item">
          <input
            type="radio"
            name={name}
            className="sr-only"
            checked={value === period}
            onChange={() => {
              onChange(period);
            }}
          />
          <span className="seg__face">{PERIOD_LABEL[period]}</span>
        </label>
      ))}
    </fieldset>
  );
}

interface SourceColumnProps {
  readonly label: string;
  readonly note: string;
  readonly row: StatsRow | null;
  readonly period: StatsPeriod;
  readonly block: SentinelStatsBlock;
}

/** 有顺向收益却没有基准差：这段时间没有可比的基准（旧快照，或早先导入、没带基准的回放样本）。 */
function lacksBaseline(row: StatsRow | null): boolean {
  return row?.by_window.some((w) => w.avg_ret_pct !== null && w.edge_pct === null) ?? false;
}

function SourceColumn({ label, note, row, period, block }: SourceColumnProps) {
  const headingId = useId();
  return (
    <section className="shealth__col" aria-labelledby={headingId}>
      <div className="shealth__head">
        <h3 className="shealth__title" id={headingId}>
          {label}
        </h3>
        {row === null ? null : <span className="num">n={row.n}</span>}
      </div>
      <p className="shealth__note">
        {note}
        {lacksBaseline(row) ? "这一栏没有同期基准，「相对同期基准」留空。" : null}
      </p>
      {row === null ? (
        <p className="shealth__none tone-na">
          {period === "30d" ? PERIOD_LABEL["30d"] : ""}没有{label}样本
        </p>
      ) : (
        <StatsTable
          label={`${label} · ${PERIOD_LABEL[period]}`}
          windows={block.windows_h}
          lines={statsTable(row, block.windows_h, block.baseline)}
        />
      )}
    </section>
  );
}

interface MethodProps {
  readonly directional: boolean;
  readonly windows: readonly number[];
  readonly ruleVersion: string;
}

/** 口径小字。拼成一个字符串再渲染：写在 JSX 里换行会在中文之间多出空格。 */
function Method({ directional, windows, ruleVersion }: MethodProps) {
  const text = [
    `历史统计：这条规则过去触发之后的 ${windows.join(" / ")} 小时里价格走了多少，只说明过去。`,
    directional
      ? "「顺向」指价格朝事件提示的方向走；顺向占比下面的小字是 95% 区间，按互不重叠的次数计算，次数越少区间越宽。相对同期基准 = 平均顺向收益减去同一时期不看任何信号的平均收益（按方向折算）；线上与回放各减自己那段历史的。"
      : "这类事件没有方向，不统计顺向占比与顺向收益，只看幅度。",
    "收益从触发时的价格算到窗口末的收盘价；最大有利、最大不利从触发后第一根完整的 15 分钟 K 线看起；窗口走完才计入，数据不全的不计入；",
    `已回填不满 ${SAMPLE_GATES.minN} 次只显示次数，不满 ${SAMPLE_GATES.okN} 次记「低置信」；基准不满 ${SAMPLE_GATES.minN} 个时点只显示个数，「相对同期基准」也不给。`,
    "「扎堆占比」是与上一次触发间隔小于窗口的比例，越高说明样本越不独立。",
    `口径为自定基线（${ruleVersion}）。`,
  ].join("");
  return <p className="panel__note">{text}</p>;
}

const BASELINES: Readonly<Record<StatsSource, { readonly title: string; readonly note: string }>> = {
  live: {
    title: "同期基准",
    note: "线上有事件以来每 4 小时取一个时点，不看任何信号，同样的窗口平均下来的表现。",
  },
  replay: {
    title: "回放同期基准",
    note: "回放样本那段历史里每 4 小时取一个时点，算法相同；只和「回放」一栏比，不与线上的混在一起。",
  },
};

interface BaselineProps {
  readonly block: SentinelStatsBlock;
  readonly period: StatsPeriod;
  readonly source: StatsSource;
}

function Baseline({ block, period, source }: BaselineProps) {
  const { title, note } = BASELINES[source];
  return (
    <section className="shealth__base">
      <h3 className="shealth__title">
        {title} · {PERIOD_LABEL[period]}
      </h3>
      <p className="shealth__note">{note}</p>
      <StatsTable label={title} windows={block.windows_h} lines={baselineTable(block, period, source)} />
    </section>
  );
}

export interface SentinelStatsDrawerProps {
  readonly event: StatsKey;
  readonly view: RuleStatsView;
  readonly nowMs: number;
  readonly onClose: () => void;
}

/** 「哨兵体检」抽屉：一条规则过去触发之后的完整统计，线上与回放分两栏，下面是各自的同期基准。 */
export function SentinelStatsDrawer({ event, view, nowMs, onClose }: SentinelStatsDrawerProps) {
  const { block, stats, level, generatedMs } = view;
  const [period, setPeriod] = useState<StatsPeriod>(() => defaultPeriod(stats));
  const age = ageText(level);
  const meta = `${event.rule_id} · ${dirText(event.dir, "bias")} · ${SEVERITY_TEXT[event.severity]} · ${event.rule_version}`;
  return (
    <Drawer title="哨兵体检" meta={meta} onClose={onClose}>
      <div className="shealth">
        <div className="shealth__bar">
          <PeriodSwitch value={period} onChange={setPeriod} />
          <span className="shealth__updated">更新于 {fmtAge(nowMs - generatedMs)}</span>
        </div>
        {age === null ? null : (
          <p className="shealth__age" role="status">
            {age}：下面是 {fmtAge(nowMs - generatedMs)}算出来的统计。
          </p>
        )}
        <div className="shealth__cols">
          {SOURCES.map(({ id, label, note }) => (
            <SourceColumn
              key={id}
              label={label}
              note={note}
              row={stats[id][period]}
              period={period}
              block={block}
            />
          ))}
        </div>
        <Baseline block={block} period={period} source="live" />
        {hasBaseline(block, period, "replay") ? <Baseline block={block} period={period} source="replay" /> : null}
        <Method directional={event.dir !== 0} windows={block.windows_h} ruleVersion={block.rule_version} />
      </div>
    </Drawer>
  );
}
