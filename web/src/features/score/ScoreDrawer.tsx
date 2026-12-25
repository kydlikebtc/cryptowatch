import { useId } from "react";
import type { ReactNode } from "react";

import { Drawer } from "../../components/Drawer.tsx";
import { Num } from "../../components/Num.tsx";
import type { ScoreBlock, ScoreView, ShadowTrack, TopFactor } from "../../contract/index.ts";
import { fmtDate, fmtDateTime, fmtInt, toneOf } from "../../lib/format.ts";
import { fmtSigned } from "../../lib/formatMarket.ts";
import { FactorTable } from "./FactorTable.tsx";
import { ScoreHistory } from "./ScoreHistory.tsx";
import { ShadowTrackTable } from "./ShadowTrackTable.tsx";
import { evidenceLegend, hasEvidence, scorerEvidenceText } from "./evidenceModel.ts";
import {
  bandTone,
  icText,
  sampleText,
  scoreText,
  shareText,
  splitFactors,
  statusText,
  tableSetText,
  versionText,
} from "./scoreModel.ts";

interface SectionProps {
  readonly title: string;
  readonly children: ReactNode;
}

function Section({ title, children }: SectionProps) {
  const id = useId();
  return (
    <section className="scorecard__sec" aria-labelledby={id}>
      <h3 className="scorecard__h" id={id}>
        {title}
      </h3>
      {children}
    </section>
  );
}

function Fact({ name, children }: { readonly name: string; readonly children: ReactNode }) {
  return (
    <div className="scorecard__fact">
      <dt>{name}</dt>
      <dd>{children}</dd>
    </div>
  );
}

function Verdict({ view }: { readonly view: ScoreView }) {
  if (view.score === null) return <Num tone="na">{view.band_label}</Num>;
  return (
    <Num tone={bandTone(view.band)}>
      {scoreText(view.score)} {view.band_label}
    </Num>
  );
}

function Coverage({ view }: { readonly view: ScoreView }) {
  return (
    <>
      {shareText(view.coverage)}，核心层 {shareText(view.core_coverage)}（{view.n_used} / {view.n_total} 个因子）
    </>
  );
}

/** 版本、样本与检验情况：全部来自块里的 disclosure，没有的如实写没有。 */
function About({ block }: { readonly block: ScoreBlock }) {
  const { live, disclosure } = block;
  return (
    <dl className="scorecard__facts">
      <Fact name="状态">{statusText(live, disclosure)}</Fact>
      <Fact name="正式值">
        <Verdict view={live} /> · {fmtDateTime(block.as_of_ms)}
      </Fact>
      <Fact name="覆盖率">
        <Coverage view={live} />
      </Fact>
      <Fact name="版本">
        <span className="num">{versionText(live)}</span>
      </Fact>
      <Fact name="因子表">
        <span className="num">{tableSetText(block)}</span>
      </Fact>
      <Fact name="上线">
        {fmtInt(disclosure.live_days)} 天（自 {fmtDate(disclosure.live_since_ms)}）
      </Fact>
      <Fact name="长历史检验">{scorerEvidenceText(live.evidence)}</Fact>
      <Fact name="权重依据的样本">{sampleText(disclosure.sample) ?? "没有：权重是预设的，不是从历史里挑出来的"}</Fact>
      <Fact name="定权时试过的假设">
        {disclosure.hypotheses_tested === null ? "没有：权重不是试出来的" : `${fmtInt(disclosure.hypotheses_tested)} 个`}
      </Fact>
      <Fact name="留出集">
        {disclosure.holdout_checked ? "已核对" : "未核对"}
        {disclosure.ic === null ? null : ` · 秩相关 ${icText(disclosure.ic) ?? ""}`}
      </Fact>
      {live.trained === null ? null : (
        <Fact name="定权批次">
          <span className="num">{live.trained.run_id}</span>
        </Fact>
      )}
    </dl>
  );
}

function TopList({ top }: { readonly top: readonly TopFactor[] }) {
  if (top.length === 0) return <p className="tone-na">没有非零得分的因子。</p>;
  return (
    <ol className="scorecard__top">
      {top.map((item) => (
        <li key={item.factor_id}>
          <span>{item.label}</span>
          <Num tone={toneOf(item.points)}>{fmtSigned(item.points, Number.isInteger(item.points) ? 0 : 1)}</Num>
        </li>
      ))}
    </ol>
  );
}

function Shadow({ view, track }: { readonly view: ScoreView; readonly track: ShadowTrack | null }) {
  return (
    <Section title="影子版本">
      <p className="scorecard__hint">与线上版本从同一张因子表里各取各的因子、各算一遍，只用来核对新版本，不影响线上分数。</p>
      <dl className="scorecard__facts">
        <Fact name="状态">{statusText(view, null)}</Fact>
        <Fact name="正式值">
          <Verdict view={view} />
        </Fact>
        <Fact name="覆盖率">
          <Coverage view={view} />
        </Fact>
        <Fact name="版本">
          <span className="num">{versionText(view)}</span>
        </Fact>
        <Fact name="长历史检验">{scorerEvidenceText(view.evidence)}</Fact>
      </dl>
      {track === null ? <p className="tone-na">这份快照没有与线上版本的对照。</p> : <ShadowTrackTable track={track} />}
    </Section>
  );
}

export interface ScoreDrawerProps {
  readonly block: ScoreBlock;
  readonly onClose: () => void;
}

/** 「口径与局限」抽屉：披露句放在最前面，后面是版本与依据、曲线、贡献、因子表与影子版本。 */
export function ScoreDrawer({ block, onClose }: ScoreDrawerProps) {
  const { scored, watch } = splitFactors(block.factors);
  const tested = hasEvidence(block);
  return (
    <Drawer title="综合评分：口径与局限" meta={block.live.scorer_version} onClose={onClose}>
      <div className="scorecard">
        <Section title="请先读这几句">
          <ul className="scorecard__notes">
            {block.disclosure.notes.map((note) => (
              <li key={note}>{note}</li>
            ))}
          </ul>
        </Section>
        <Section title="版本与依据">
          <About block={block} />
        </Section>
        <Section title="近 30 日正式分数">
          <ScoreHistory history={block.history} replayed={block.replayed} range={block.range_30d} />
        </Section>
        <Section title="贡献最大的因子">
          <TopList top={block.live.top} />
        </Section>
        <Section title={`计分因子（${scored.length}）`}>
          {tested ? <p className="scorecard__hint">{evidenceLegend(block)}</p> : null}
          <FactorTable label="计分因子" rows={scored} tested={tested} />
        </Section>
        <Section title={`只观察、不计分（${watch.length}）`}>
          <FactorTable label="只观察、不计分" rows={watch} tested={tested} />
        </Section>
        {block.shadow === null ? null : <Shadow view={block.shadow} track={block.shadow_track} />}
      </div>
    </Drawer>
  );
}
