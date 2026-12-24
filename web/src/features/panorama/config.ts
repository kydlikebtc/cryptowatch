import type { PanoramaViewId } from "../../contract/index.ts";

/**
 * 全景图的全部可调参数（自定基线，只影响显示，不改变数据口径）。
 * 阈值类口径（桶宽、门槛、窗口）一律来自数据块，这里不写。
 */
export const PANORAMA_CONFIG = {
  storageKey: "cd.panorama.v1",
  defaultViewId: "24h" as PanoramaViewId,
  /** 画布能适配的最小宽度，以及拿不到容器宽度时（非浏览器环境）的兜底值。 */
  minWidth: 280,
  fallbackWidth: 960,
  /** 默认字号档的根字号（px）：其余档位按与它的比值缩放轴宽与行高。 */
  baseFontPx: 13,
  /** 位图倍率上限：再高只增加显存，看不出差别。 */
  maxDpr: 3,
  layout: {
    /** 画布宽度小于它时，右侧剖面泳道改为堆叠到下方。 */
    narrowPx: 720,
    headH: 30,
    mainH: 420,
    narrowMainH: 300,
    axisW: 62,
    profileW: 148,
    profileGap: 10,
    laneH: 54,
    laneGap: 8,
    timeH: 22,
    stackedProfileH: 260,
  },
  zoom: {
    /** 缩放后至少保留多少列。 */
    minCols: 12,
    stepFactor: 1.3,
    /** 滚轮每像素的缩放强度（指数）。 */
    wheelPerPx: 0.0022,
    /** 单个滚轮事件最多缩放多少倍。 */
    wheelMaxFactor: 1.6,
    /** 滚轮按「行 / 页」计量时折算成多少像素。 */
    wheelLinePx: 16,
    wheelPagePx: 320,
    /** 键盘平移一次移动窗口的几分之一。 */
    keyPanShare: 0.15,
    /** 已经缩到头再往外连滚几次，换到相邻的更长周期。 */
    widenNotches: 3,
    /**
     * 触控板一次滑动会上报几十个小位移：攒够这么多像素才算滚了一次。
     * 要小于鼠标滚一格的位移（按行上报的浏览器一格是 3 行、48 像素），否则滚三格只算两次。
     */
    widenNotchPx: 40,
    /** 停这么久再滚就重新数。 */
    widenIdleMs: 1_000,
    /** 换过周期后，要停这么久才接着数：触控板的惯性不会一口气滚到 7 天。 */
    widenRestMs: 250,
  },
  price: {
    /** 自适应时在 K 线高低点之外留白的比例。 */
    padShare: 0.08,
    /** 自适应时价格轴至少覆盖几个价格桶。 */
    minBins: 3,
    /** 手动拉伸的极限：最窄为桶宽的几分之一，最宽为中间价的百分之几（要容得下最宽的预设 ±35%）。 */
    minSpanBins: 0.5,
    maxSpanPct: 80,
    /** 在价格轴上拖动，每像素的拉伸强度（指数）。 */
    dragPerPx: 0.006,
    /** 自适应时上下拖过这么多像素、且不是横着拖，才转成手动：左右平移时手抖不该把价格轴锁住。 */
    pinDragPx: 8,
    pinDragSlope: 0.5,
    presetsPct: [3, 5, 10, 20, 35],
  },
  heat: {
    /** 色阶分几级；alphas[0] 对应「没有量」。 */
    alphas: [0, 0.16, 0.3, 0.45, 0.6, 0.78],
    /** 以全视图绝对值的这个分位作为满色，避免一个极值把其余单元压成同一级。 */
    refQuantile: 0.95,
    /** 单元在屏幕上小于它就把相邻单元合并后再画。 */
    minCellPx: 3,
    /** 单元大于它才留缝、画方向边线。 */
    detailMinPx: 6,
  },
  bubble: { minR: 2, maxR: 13, refQuantile: 0.98 },
  candle: { minColPx: 3, bodyShare: 0.62, minBodyPx: 1 },
  marks: {
    /** 相邻结构线标签的最小间距。 */
    labelGapPx: 13,
    /** 主画布里最多画几条结构线（按优先级取）。 */
    maxLines: 60,
    /** 光标离标记 / 结构线多近算命中。 */
    hitPx: 9,
    markerR: 4.5,
  },
  /** 由模型或公开聚合数据推算的梯度类别：画虚线 / 空心，图例归到「推断 / 模型」。 */
  estimateCategories: ["liq_est", "liq_est_swept", "cex_batch"],
  axis: { priceGapPx: 34, timeGapPx: 78 },
  tip: { width: 268, narrowWidth: 212, inset: 8 },
  /** HL 成本带与清算估算带只算现价上下这么多（服务端规则的 range_pct，块里没有带）；清算地图的在块里。 */
  profileRangePct: 15,
  /** OI 数据最细 5 分钟一点：列宽比它小的视图没有 OI 与四象限。 */
  oiStepMs: 300_000,
  profile: {
    /** 价位条最小高度。 */
    minBarPx: 1.5,
    hatchGapPx: 5,
    /** 明细里最多列出几条批次。 */
    maxTipBatches: 4,
  },
  /** 单个图层一次绘制超过这么久就记一条告警日志。 */
  slowPaintMs: 16,
} as const;

export type PanoramaConfig = typeof PANORAMA_CONFIG;
