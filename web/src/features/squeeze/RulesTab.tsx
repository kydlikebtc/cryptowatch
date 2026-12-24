import { CrossTag, StageBadge } from "../../components/badges.tsx";
import type { SqueezeRules } from "../../contract/index.ts";
import { describeFactors, describePairing, describePrefilter, describeSignals } from "./ruleText.ts";
import type { FactorText } from "./ruleText.ts";

function FactorCard({ factor }: { readonly factor: FactorText }) {
  return (
    <article className={`rule rule--${factor.key}`}>
      <h3 className="rule__title">
        <span className="rule__key num">{factor.key.toUpperCase()}</span>
        {factor.label}
        <span className="rule__max num">满分 {factor.maxScore}</span>
      </h3>
      {factor.note ? <p className="rule__note">{factor.note}</p> : null}
      <ul className="rule__lines num">
        {factor.lines.map((line) => (
          <li key={line}>{line}</li>
        ))}
      </ul>
    </article>
  );
}

function StageRules({ rules }: { readonly rules: SqueezeRules }) {
  return (
    <section className="rulesec">
      <h3 className="rulesec__title">阶段判定（按顺序，命中即止）</h3>
      <ol className="stagelist">
        {rules.stages.map((stage) => (
          <li key={stage.code} className="stagelist__item">
            <StageBadge code={stage.code} label={stage.label} />
            <span className="stagelist__cond num">{stage.description}</span>
            <span className="stagelist__hint">{stage.action_hint}</span>
          </li>
        ))}
      </ol>
    </section>
  );
}

function BulletSection({ title, lines }: { readonly title: string; readonly lines: readonly string[] }) {
  return (
    <section className="rulesec">
      <h3 className="rulesec__title">{title}</h3>
      <ul className="rule__lines num">
        {lines.map((line) => (
          <li key={line}>{line}</li>
        ))}
      </ul>
    </section>
  );
}

function DualRules({ rules }: { readonly rules: SqueezeRules }) {
  return (
    <section className="rulesec">
      <h3 className="rulesec__title">双所标签（取命中的最高优先级）</h3>
      <p className="rule__note">{describePairing(rules.dual)}</p>
      <ul className="duallist">
        {rules.dual.tags.map((tag) => (
          <li key={tag.prio} className="duallist__item">
            <CrossTag tag={tag.tag} prio={tag.prio} />
            <span>{tag.description}</span>
          </li>
        ))}
      </ul>
    </section>
  );
}

/** 「6 因子逻辑」标签页：把服务端下发的 rules 原样渲染出来。 */
export function RulesTab({ rules }: { readonly rules: SqueezeRules }) {
  return (
    <div className="stack">
      <p className="note">
        规则版本 <span className="num">{rules.rule_version}</span> · 六个因子相加，总分封顶{" "}
        {rules.score_cap}；缺数据的因子记 0 分；每个因子取命中的最高一档。总分 ≥{" "}
        {rules.list_min_score} 或处于非观察阶段才会入榜。
      </p>
      <div className="rulegrid">
        {describeFactors(rules.factors).map((factor) => (
          <FactorCard key={factor.key} factor={factor} />
        ))}
      </div>
      <StageRules rules={rules} />
      <div className="rulecols">
        <BulletSection title="粗筛入围条件" lines={describePrefilter(rules.prefilter)} />
        <DualRules rules={rules} />
        <BulletSection title="信号与归因" lines={describeSignals(rules.signals)} />
      </div>
    </div>
  );
}
