import "./suspect.css";

import type { SuspectCombos, SuspectModel, Suspected } from "../../contract/index.ts";
import { fmtDateTime } from "../../lib/format.ts";
import {
  SIDE_TEXT,
  baseRates,
  combosText,
  compareText,
  featureText,
  historyText,
  overview,
  scoreView,
} from "./suspectModel.ts";

const TITLE = "疑似拐点（提前预警）";

/** 还给不出结论：写明原因，不留空白。 */
function Unavailable({ reason }: { readonly reason: string | null }) {
  return (
    <p className="pvs__suspected" data-testid="pivot-suspected">
      <span>{TITLE}</span>
      <span className="ptag ptag--soon">{reason ?? "暂不可用"}</span>
      <span className="tone-na">目前只给已确认的拐点与未确认极值的进度。</span>
    </p>
  );
}

function Features({ model }: { readonly model: SuspectModel }) {
  return (
    <ul className="susp__features">
      {model.features.map((feature) => {
        const view = featureText(feature, model.kind);
        return (
          <li key={feature.id} className={`susp__feature susp__feature--${view.state}`}>
            <span aria-hidden="true">{view.mark}</span>
            <span>{view.text}</span>
            <span className="susp__status">{view.status}</span>
          </li>
        );
      })}
    </ul>
  );
}

interface ModelProps {
  readonly model: SuspectModel;
  readonly baseRowsPct: number | null;
}

function ModelCard({ model, baseRowsPct }: ModelProps) {
  const { score, threshold, note } = scoreView(model);
  return (
    <li className={`susp__model${model.fired ? " susp__model--fired" : ""}`} data-testid="suspect-model">
      <div className="susp__head">
        <span className="susp__id num">{model.id}</span>
        <strong>{model.label}</strong>
        {model.fired ? <span className="ptag ptag--hot">触发</span> : null}
      </div>
      <p className="susp__score">
        得分 <strong className="num">{score}</strong> / 阈值 <span className="num">{threshold}</span>
        {note === null ? null : <span className="tone-na">（{note}）</span>}
      </p>
      <Features model={model} />
      <p className={`susp__history susp__history--${model.sample_tag}`}>
        {historyText(model)}
        {model.precision_pct === null ? null : (
          <span
            className="ptag"
            title={
              model.in_sample
                ? "阈值选定之后的触发还不足 30 次，这里是选阈值时用过的历史，数字偏乐观"
                : "只统计阈值选定之后才出现的触发"
            }
          >
            {model.in_sample ? "样本内" : "样本外"}
          </span>
        )}
      </p>
      <p className="susp__compare">{compareText(model, baseRowsPct)}</p>
    </li>
  );
}

function Combos({ combos }: { readonly combos: SuspectCombos }) {
  return (
    <div className="susp__combos" role="group" aria-label="组合库">
      <p>
        <strong>组合库</strong> {combosText(combos).join(" · ")}
      </p>
      {combos.active_hits.length === 0 ? (
        <p className="tone-na">这根 K 线没有命中已激活的组合</p>
      ) : (
        <ul className="susp__hits" aria-label="当前命中的组合">
          {combos.active_hits.map((hit) => (
            <li key={`${hit.kind}:${hit.combo_id}`} title={hit.combo_id}>
              <span className="ptag">{SIDE_TEXT[hit.kind]}</span> {hit.label}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function Note({ version }: { readonly version: string | null }) {
  return (
    <p className="susp__note">
      {[
        "历史精度 = 近一年里触发之后，前后一根 4H 内真的出现小级别拐点的占比；收盘那一刻拐点就已经确认的不算，",
        "那时再提示已经晚了，精度与基准率都把它们剔除。提升倍数对照同方向「已创新高 / 新低」的 K 线，不对照全部 K 线。",
        "触发常常扎堆，相邻几次往往不独立，实际把握比区间显示的更低。四个模型并行，只数触发了几个，不合成总概率。",
        "组合每周重估一次，见顶与见底合在一起做多重检验校正。",
        `条件、分值与阈值为自定基线${version === null ? "" : `（${version}）`}。`,
      ].join("")}
    </p>
  );
}

/** 疑似拐点：四个并行模型 + 组合库摘要。数据来自 pivots 块的 `suspected`，由拐点卡传入。 */
export function SuspectView({ suspected }: { readonly suspected: Suspected }) {
  if (!suspected.available || suspected.models.length === 0) {
    return <Unavailable reason={suspected.reason} />;
  }
  const head = overview(suspected);
  return (
    <section className="susp" data-testid="pivot-suspected" aria-label="疑似拐点">
      <div className="susp__overview">
        <strong>{TITLE}</strong>
        <span className={`ptag${head.fired > 0 ? " ptag--hot" : ""}`}>{head.text}</span>
        <span>{head.side}</span>
        <span className="susp__asof">依据 {fmtDateTime(suspected.as_of_ms)} 收盘的 4H K 线</span>
      </div>
      <p className="susp__base">
        基准率{" "}
        {baseRates(suspected)
          .map((rate) => `${rate.label} ${rate.text}`)
          .join(" · ")}
      </p>
      <ul className="susp__models" aria-label="疑似拐点模型">
        {suspected.models.map((model) => (
          <ModelCard key={model.id} model={model} baseRowsPct={suspected.base_rate_rows_pct} />
        ))}
      </ul>
      {suspected.combos === null ? null : <Combos combos={suspected.combos} />}
      <Note version={suspected.rule_version} />
    </section>
  );
}
