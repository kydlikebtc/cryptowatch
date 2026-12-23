import { useId } from "react";
import type { ReactNode } from "react";

import { ExchangeTag, StageBadge } from "../../components/badges.tsx";
import { ExtLink } from "../../components/ExtLink.tsx";
import { Pct } from "../../components/Num.tsx";
import { APP_CONFIG } from "../../config.ts";
import type { SqueezeBlock, SqueezeCandidate, StageCode } from "../../contract/index.ts";
import { fmtDuration, fmtInt } from "../../lib/format.ts";
import { computeKpis } from "./kpis.ts";

interface KpiCellProps {
  readonly label: string;
  readonly value: ReactNode;
  readonly sub: ReactNode;
  readonly accent?: StageCode;
}

function KpiCell({ label, value, sub, accent }: KpiCellProps) {
  const id = useId();
  return (
    <div className={accent ? `kpi kpi--${accent}` : "kpi"} role="group" aria-labelledby={id}>
      <div className="kpi__label" id={id}>
        {label}
      </div>
      <div className="kpi__value num">{value}</div>
      <div className="kpi__sub">{sub}</div>
    </div>
  );
}

function TopPick({ top }: { readonly top: SqueezeCandidate | null }) {
  if (!top) return <KpiCell label="头号标的" value="—" sub="暂无" />;
  return (
    <KpiCell
      label="头号标的"
      value={
        <ExtLink href={top.trade_url} className="kpi__link" title="打开交易页">
          {top.sym}
          <span className="kpi__score">{top.squeeze_score}</span>
        </ExtLink>
      }
      sub={
        <>
          <ExchangeTag exchange={top.exchange} />
          <StageBadge code={top.stage_code} label={top.stage_label} compact />
          <Pct value={top.chg_24h_pct} digits={1} />
        </>
      }
    />
  );
}

/** 妖币页顶部的 6 个关键指标。 */
export function KpiStrip({ block }: { readonly block: SqueezeBlock }) {
  const { gradeS, gradeA } = APP_CONFIG.squeeze;
  const kpis = computeKpis(block, { gradeS, gradeA });
  const stageLabel = (code: StageCode): string =>
    block.rules.stages.find((stage) => stage.code === code)?.label ?? code;
  return (
    <section className="kpis" aria-label="关键指标">
      <KpiCell
        label="扫描覆盖"
        value={fmtInt(kpis.universe.total)}
        sub={
          <>
            <span>币安 {fmtInt(kpis.universe.binance)}</span>
            <span>OKX {fmtInt(kpis.universe.okx)}</span>
            <span>深扫 {fmtInt(kpis.deepScanned.total)}</span>
            <span>耗时 {fmtDuration(block.run.duration_ms)}</span>
          </>
        }
      />
      <KpiCell
        label="双所重合"
        value={kpis.dualCount}
        sub={<span>强共振 {kpis.strongDualCount}</span>}
      />
      <KpiCell label="S 级" value={kpis.sCount} sub={<span>{stageLabel(gradeS)}</span>} accent={gradeS} />
      <KpiCell label="A 级" value={kpis.aCount} sub={<span>{stageLabel(gradeA)}</span>} accent={gradeA} />
      <KpiCell
        label="暴拉 / 负费率"
        value={
          <>
            <span className="kpi__pump">{kpis.pumpingCount}</span>
            <span className="kpi__slash">/</span>
            <span>{kpis.negFundingCount}</span>
          </>
        }
        sub={<span>入榜 {kpis.listed} 个</span>}
      />
      <TopPick top={kpis.top} />
    </section>
  );
}
