/** 性能验收线与测量参数（规格第 14 节）。 */
export const PERF_BUDGET = {
  /** 连续缩放与拖动的时长。 */
  durationMs: 10_000,
  /** 帧耗时 P95 上限。 */
  frameP95Ms: 33,
  /** 单次整图重绘上限。 */
  repaintMs: 50,
  /** 每种重绘触发方式各测几次。 */
  repaintRounds: 6,
  /** 测量期间推送实时价的间隔。 */
  priceTickMs: 500,
} as const;
