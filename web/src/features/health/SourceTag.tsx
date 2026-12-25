import { useNow } from "../../app/hooks.ts";
import { ErrorBoundary } from "../../components/ErrorBoundary.tsx";
import { InfoTip } from "../../components/InfoTip.tsx";
import { APP_CONFIG } from "../../config.ts";
import { describeSource } from "./health.ts";
import { sourceTagText } from "./sourceCards.ts";
import type { CardId, DownSource } from "./sourceCards.ts";
import { useDownSources } from "./useDownSources.ts";

function detailText(down: readonly DownSource[], nowMs: number): string {
  const sources = down.flatMap((row) => row.sources).map((source) => describeSource(source, nowMs));
  return `${sources.join("；")}。来自它的数字可能不是最新，或暂时缺少。`;
}

function Tag({ card }: { readonly card: CardId }) {
  const down = useDownSources(card);
  const nowMs = useNow(APP_CONFIG.health.tickMs);
  if (down.length === 0) return null;
  const detail = detailText(down, nowMs);
  return (
    <span className="fresh__tag fresh__tag--delayed" role="status" title={detail}>
      <InfoTip text={detail} title={detail}>
        {sourceTagText(down)}
      </InfoTip>
    </span>
  );
}

/**
 * 卡片标题右侧的「数据源异常：Bybit」；悬停或点一下看原因与上次成功的时间。没有异常时什么都不显示。
 * 每张卡都挂着它，所以自带一层边界：这个标记算不出来时只是不显示，不能让所有卡片一起倒。
 */
export function SourceTag({ card }: { readonly card: CardId }) {
  return (
    <ErrorBoundary area={`sourceTag:${card}`} fallback={() => null}>
      <Tag card={card} />
    </ErrorBoundary>
  );
}

/** KPI 条没有标题栏：断开时在格子下面单独占一行说明。 */
export function KpiSourceStatus() {
  const down = useDownSources("kpi");
  const nowMs = useNow(APP_CONFIG.health.tickMs);
  if (down.length === 0) return null;
  const detail = detailText(down, nowMs);
  return (
    <p className="kpis__status kpis__status--delayed" role="status" title={detail}>
      <InfoTip text={detail}>{sourceTagText(down)}，对应指标可能不是最新。</InfoTip>
    </p>
  );
}
