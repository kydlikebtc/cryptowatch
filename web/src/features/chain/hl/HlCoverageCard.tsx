import type { HlPositionsBlock } from "../../../contract/index.ts";
import { fmtInt, fmtPct, fmtUsdM } from "../../../lib/format.ts";
import { BlockPanel } from "../../terminal/BlockPanel.tsx";
import { MeterBar } from "../shared/Bars.tsx";
import { EvidenceLine } from "../shared/Evidence.tsx";
import { StatItem } from "../shared/StatItem.tsx";
import { COVERAGE_TEXT, coverageBarPct, sourceSummary } from "./hlModel.ts";

function SourceStat({ block }: { readonly block: HlPositionsBlock }) {
  const summary = sourceSummary(block.data_health);
  const bad = summary.failing.length > 0;
  return (
    <StatItem label="链上服务数据源" title={block.data_health.map((s) => s.source).join("、")}>
      <span className={bad ? "cov__bad" : undefined} role={bad ? "status" : undefined}>
        {summary.okN}/{summary.total} 正常
        {bad ? <span className="cov__fail">异常：{summary.failing.join("；")}</span> : null}
      </span>
    </StatItem>
  );
}

function CoverageHead({ block }: { readonly block: HlPositionsBlock }) {
  const { coverage } = block;
  const text = COVERAGE_TEXT[coverage.state];
  const pct = fmtPct(coverage.pct, { digits: 1, signed: false });
  const label = coverage.pct === null ? "覆盖率暂时算不出来" : `被追踪仓位占全市场 OI 的 ${pct}`;
  return (
    <div className="cov__head">
      <div className="cov__figure">
        <strong className="cov__pct num">{pct}</strong>
        <span className={`ptag ptag--${text.tag}`} data-testid="coverage-state">
          {text.label}
        </span>
      </div>
      <div className="cov__track">
        <MeterBar pct={coverageBarPct(coverage.pct)} label={label} tone="accent" />
        <p className="cov__scale">
          被追踪 <span className="num">{fmtUsdM(coverage.tracked_usd_m)}</span> / 全市场 OI{" "}
          <span className="num">{fmtUsdM(coverage.oi_usd_m)}</span>
          <span className="tone-na">（OI 为多空两侧之和）</span>
        </p>
      </div>
      <p className="cov__hint">{coverage.pct === null ? "取不到全市场 OI，覆盖率暂时算不出来" : text.hint}</p>
    </div>
  );
}

function CoverageBody({ block }: { readonly block: HlPositionsBlock }) {
  const { coverage } = block;
  return (
    <div className="cov">
      <EvidenceLine kind="measured">逐个地址查询得到的真实仓位；没有追踪到的地址不在里面</EvidenceLine>
      <CoverageHead block={block} />
      <dl className="stats">
        <StatItem label="计入户数" title="有仓位、且没有超过刷新时限的地址数">
          {fmtInt(coverage.tracked_n)}
        </StatItem>
        <StatItem label="热层地址" title="刷新最勤的一层地址；含暂无仓位的，不等于计入户数">
          {fmtInt(coverage.hot_n)}
        </StatItem>
        <StatItem label="过期未计入" title="有仓位但超过刷新时限，没有计入任何一张图">
          {fmtInt(coverage.stale_n)}
        </StatItem>
        <StatItem label="地址宇宙" title="已知的全部地址，含没有仓位的">
          {fmtInt(coverage.universe_n)}
        </StatItem>
        <StatItem label="未计入：无强平价" title="名义额够得上清算地图门槛的仓位里，接口不给强平价的占比（统一账户、组合保证金等）；这些仓位不进清算地图">
          {fmtPct(coverage.liq_px_missing_pct, { digits: 2, signed: false })}
        </StatItem>
        <SourceStat block={block} />
      </dl>
    </div>
  );
}

/** HL 持仓覆盖率：被追踪地址的仓位占全市场的多少，以及哪些没有计入。订阅 hl_positions 块。 */
export function HlCoverageCard() {
  return (
    <BlockPanel
      name="hl_positions"
      card="hlCoverage"
      title="HL 持仓覆盖率 · 实测"
      className="panel--chain"
      note={(block) =>
        `覆盖率 = 被追踪地址的 ${block.symbol} 仓位合计 ÷ 全市场 OI，分子分母都按多空两侧之和计；两边取数有时差，可能略超过 100%。分层、时限与状态门槛为自定基线（${block.rule_version}）。`
      }
    >
      {(block) => <CoverageBody block={block} />}
    </BlockPanel>
  );
}
