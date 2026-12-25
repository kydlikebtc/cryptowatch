import { useId, useState } from "react";

import { StageBadge } from "../../components/badges.tsx";
import { HintTh } from "../../components/HintTh.tsx";
import { Num, Pct } from "../../components/Num.tsx";
import type { SqueezeBlock, StageEdge, StagePerf } from "../../contract/index.ts";
import { fmtPct } from "../../lib/format.ts";
import { SAMPLE_GATES } from "../sentinel-stats/statsModel.ts";
import { edgeBenchmark, edgeOf } from "./benchmark.ts";
import { BenchmarkLines } from "./BenchmarkLines.tsx";
import { perfCell, perfPeriods, perfRows, perfWindows } from "./stagePerf.ts";
import type { PerfCell, PerfRow } from "./stagePerf.ts";

const periodText = (days: number): string => `近 ${days} 日`;

interface PeriodSwitchProps {
  readonly periods: readonly number[];
  readonly value: number;
  readonly onChange: (days: number) => void;
}

function PeriodSwitch({ periods, value, onChange }: PeriodSwitchProps) {
  const name = useId();
  return (
    <fieldset className="seg seg--mini">
      <legend className="sr-only">统计周期</legend>
      {periods.map((days) => (
        <label key={days} className="seg__item">
          <input
            type="radio"
            name={name}
            className="sr-only"
            checked={value === days}
            onChange={() => {
              onChange(days);
            }}
          />
          <span className="seg__face">{periodText(days)}</span>
        </label>
      ))}
    </fieldset>
  );
}

/** 一个阶段在一个窗口上的表现；样本不足时只有次数。 */
function Cell({ cell, edge }: { readonly cell: PerfCell | null; readonly edge: StageEdge | null }) {
  if (cell === null) return <td className="tbl__td tbl__td--right tone-na">—</td>;
  if (cell.kind === "insufficient") {
    return (
      <td className="tbl__td tbl__td--right outcome">
        <span className="pending">样本不足</span>
        <span className="outcome__range">已回填 {cell.filled} 次</span>
      </td>
    );
  }
  return (
    <td className="tbl__td tbl__td--right outcome" title={cell.title}>
      <Pct value={cell.avgRet} />
      <span className="outcome__range num">中位 {fmtPct(cell.medRet)}</span>
      <span className="outcome__range num">胜率 {cell.winText}</span>
      <span className="outcome__range num">
        {fmtPct(cell.mfe, { digits: 1 })} / {fmtPct(cell.mae, { digits: 1 })}
      </span>
      <BenchmarkLines text={edgeBenchmark(edge)} />
      <span className="outcome__range">{cell.countText}</span>
    </td>
  );
}

function windowCell(perf: StagePerf, hours: number): PerfCell | null {
  const stats = perf.by_window.find((item) => item.window_h === hours);
  return stats === undefined ? null : perfCell(stats);
}

interface RowProps {
  readonly row: PerfRow;
  readonly windows: readonly number[];
  readonly periodD: number;
  /** 现行规则版本；别的版本的行另外标出来。 */
  readonly current: string;
}

function Row({ row: { stage, perf }, windows, periodD, current }: RowProps) {
  return (
    <tr className="tbl__row">
      <th scope="row" className="tbl__td tbl__td--left tbl__sticky">
        <StageBadge code={stage.code} label={stage.label} />
        {perf === null || perf.rule_version === current ? null : <span className="stay num">{perf.rule_version}</span>}
      </th>
      {perf === null ? (
        <td className="tbl__td tbl__td--left tone-na" colSpan={windows.length + 1}>
          规则 {current} {periodText(periodD)}没有信号
        </td>
      ) : (
        <>
          <td className="tbl__td tbl__td--right"><Num>{perf.n}</Num></td>
          {windows.map((hours) => (
            <Cell key={hours} cell={windowCell(perf, hours)} edge={edgeOf(perf, hours)} />
          ))}
        </>
      )}
    </tr>
  );
}

function PerfTable({ block, periodD }: { readonly block: SqueezeBlock; readonly periodD: number }) {
  const windows = perfWindows(block);
  return (
    <div className="tblwrap">
      <table className="tbl" aria-label={`${periodText(periodD)}阶段表现`}>
        <thead>
          <tr>
            <th scope="col" className="tbl__th tbl__th--left tbl__sticky">阶段</th>
            <HintTh scope="col" className="tbl__th tbl__th--right" hint="含还没到期、没回填上的">信号数</HintTh>
            {windows.map((hours) => (
              <HintTh key={hours} scope="col" className="tbl__th tbl__th--right" hint="平均收益、中位数、胜率（95% 区间）、平均最大有利 / 不利、比同期多少、已回填次数">
                +{hours}h
              </HintTh>
            ))}
          </tr>
        </thead>
        <tbody>
          {perfRows(block, periodD).map((row) => (
            <Row
              key={`${row.stage.code}:${row.perf?.rule_version ?? ""}`}
              row={row}
              windows={windows}
              periodD={periodD}
              current={block.rules.rule_version}
            />
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** 同期基准怎么算的；整份快照都没有基准时直说分不清。 */
function benchmarkText(benchmarked: boolean): string {
  if (!benchmarked) return "这份快照没有同期基准可比，分不出是规则有效还是大盘在涨。";
  return [
    "「比 BTC」「比同所」是平均收益减去同一批信号各自窗口里 BTC 永续、同所扫描范围等权的平均收益，单位是百分点；",
    `只用两种基准都取到的信号，不满 ${SAMPLE_GATES.minN} 次不比较。`,
  ].join("");
}

/** 口径小字。拼成一个字符串再渲染：写在 JSX 里换行会在中文之间多出空格。 */
function methodText(ruleVersion: string, benchmarked: boolean): string {
  return [
    "做多视角：每格依次是平均收益、中位数、胜率（95% 区间）、平均最大有利 / 最大不利、比同期多少、已回填次数。",
    "区间按互不重叠的次数算，同一币种在窗口内的多次信号、两所的同一币种只算一次；",
    `已回填不满 ${SAMPLE_GATES.minN} 次只写次数，不满 ${SAMPLE_GATES.okN} 次标「低置信」。`,
    benchmarkText(benchmarked),
    `只统计规则 ${ruleVersion} 记下的信号，规则升级后重新累计。`,
  ].join("");
}

/** 各阶段信号的事后表现：周期可切换，四个窗口并排。默认看最长的周期，样本最多。 */
export function StagePerfPanel({ block }: { readonly block: SqueezeBlock }) {
  const periods = perfPeriods(block);
  const [picked, setPicked] = useState<number | null>(null);
  const periodD = picked !== null && periods.includes(picked) ? picked : periods.at(-1);
  if (periodD === undefined) return null;
  // 新快照每一行都带着各窗口的基准样本数；一行信号都没有时按新口径写。
  const benchmarked = block.stage_perf.length === 0 || block.stage_perf.some((row) => row.edges.length > 0);
  return (
    <section className="stageperf" aria-label="阶段事后表现">
      <PeriodSwitch periods={periods} value={periodD} onChange={setPicked} />
      <PerfTable block={block} periodD={periodD} />
      <p className="panel__note">{methodText(block.rules.rule_version, benchmarked)}</p>
    </section>
  );
}
