import { Panel } from "../../../../src/components/Panel.tsx";
import { StateView } from "../../../../src/components/StateView.tsx";
import type { Scorer, Versions } from "../../api/schemas.ts";
import { When } from "../../components/When.tsx";

const HASH_CHARS = 10;

interface ScorerCardProps {
  readonly title: string;
  readonly scorer: Scorer | null;
  readonly missing: string;
}

function ScorerCard({ title, scorer, missing }: ScorerCardProps) {
  return (
    <section className="scorer" aria-label={title}>
      <h3 className="scorer__title">{title}</h3>
      {scorer === null ? (
        <p className="tone-na">{missing}</p>
      ) : (
        <dl className="facts">
          <dt>版本</dt>
          <dd className="num">{scorer.scorer_version}</dd>
          <dt>配置哈希</dt>
          <dd className="num" title={scorer.config_hash}>
            {scorer.config_hash.slice(0, HASH_CHARS)}
          </dd>
          <dt>状态</dt>
          <dd className="num">{scorer.status}</dd>
          <dt>首次出现</dt>
          <dd>
            <When ms={scorer.first_seen_ms} />
          </dd>
        </dl>
      )}
    </section>
  );
}

export function ScorerPanel({ scorer }: Pick<Versions, "scorer">) {
  const { live, shadow, factor_set_version: factorSet } = scorer;
  const empty = live === null && shadow === null;
  return (
    <Panel title="评分版本" meta={factorSet === null ? null : `因子集 ${factorSet}`}>
      {empty ? (
        <StateView kind="no_data" title="还没有收到评分块" />
      ) : (
        <div className="pair">
          <ScorerCard title="线上版本" scorer={live} missing="没有线上版本" />
          <ScorerCard title="影子版本" scorer={shadow} missing="没有影子版本" />
        </div>
      )}
    </Panel>
  );
}
