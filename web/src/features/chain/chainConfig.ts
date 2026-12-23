/**
 * 链上持仓层卡片的展示参数（只管「怎么摆」）。
 * 识别与判定用的阈值都在服务端的规则文件里，不在这里；块里带了的（范围、门槛、窗口）直接用块里的值。
 */
export const CHAIN_CONFIG = {
  /** 长列表默认先显示几条，其余点「显示全部」。 */
  collapsed: {
    /** 成本带：离现价最近的几条。 */
    costBands: 13,
    smartEvents: 6,
    liqEvents: 5,
    swept: 6,
  },
  /** 多空统计每 5 分钟一点：某行的数据时刻比整块落后超过三点就标「数据停在」，与服务端给空值的门槛一致。 */
  tiltStaleMs: 15 * 60_000,
  liqMap: {
    /** 每侧列出名义额最大的几档。 */
    topPerSide: 4,
    /** 图上每侧最多直接标注几档金额。 */
    labelsPerSide: 3,
    /** 价格轴大约标几个刻度。 */
    ticks: 7,
    /**
     * 画布（SVG 用户单位）。宽度按窄屏取，卡片再宽也不放大字号（样式里限制最大宽度）。
     * left / right 是价格刻度与金额标注的留白。
     */
    box: { width: 360, height: 400, left: 52, right: 62, top: 14, bottom: 8 },
    /** 两个标注至少隔开多少，近了就只留金额大的那个。 */
    labelGap: 13,
    /** 一档画出来的最小厚度。 */
    minBarHeight: 1.6,
  },
} as const;
