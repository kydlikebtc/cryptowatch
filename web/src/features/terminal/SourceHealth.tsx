import { useBlockView } from "./blockMeta.ts";

/** 页头的数据源健康：来自 market 块的 data_health（行情服务自己的数据源）。 */
export function SourceHealth() {
  const { payload } = useBlockView("market");
  if (payload === null) return <dd className="tone-na">—</dd>;
  const total = payload.data_health.length;
  const failing = payload.data_health.filter((source) => !source.ok);
  if (failing.length === 0) {
    return (
      <dd className="num" title={payload.data_health.map((s) => s.source).join("、")}>
        {total}/{total} 正常
      </dd>
    );
  }
  return (
    <dd className="srcbad" role="status">
      <span className="num">
        {total - failing.length}/{total} 正常
      </span>
      <span className="srcbad__list">异常：{failing.map((s) => `${s.source}（${s.error ?? "无错误信息"}）`).join("；")}</span>
    </dd>
  );
}
