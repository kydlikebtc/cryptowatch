import type { Severity, StageCode } from "./contract/index.ts";

/**
 * 前端所有可调参数集中在这里，业务代码不许散落魔法数字。
 * 评分与阶段阈值不在此处：它们由服务端通过 squeeze 块的 `rules` 下发。
 */
export const APP_CONFIG = {
  productName: "加密交易台",
  productTagline: "妖币雷达 · 逼空潜伏监控",
  disclaimer: "仅供研究，不构成投资建议",
  api: {
    login: "/api/auth/login",
    logout: "/api/auth/logout",
    me: "/api/me",
    blocks: "/api/blocks",
    stream: "/api/stream",
    price: "/api/price",
  },
  priceTitle: {
    /** 标签页标题上的现价最多多久改一次。 */
    minIntervalMs: 1_000,
  },
  subscription: {
    /** 离到期不到这么久时在顶栏提示。 */
    noticeMs: 7 * 86_400_000,
    /** 不到这么久时换成更醒目的样式。 */
    urgentMs: 86_400_000,
  },
  health: {
    /** 块年龄超过 cadence 的多少倍算「数据延迟」。 */
    delayedFactor: 1.5,
    /** 超过多少倍算「数据过期」。 */
    staleFactor: 3,
    /** 重新计算年龄的间隔。 */
    tickMs: 15_000,
    /** 数据源失败、且距上次成功超过这么久，才标到卡片上（与服务端的「数据源异常」哨兵同一时限）。 */
    sourceDownMs: 300_000,
    /** 隔一阵才取一次的来源：错过这么多轮、再加上面的时限才算断开（只失败一次不算，见 sourceCards.ts）。 */
    sourceMissedRounds: 2,
  },
  clock: {
    /** 本地时钟与服务端相差超过这么多才校正（Date 头只有秒级精度，还叠加网络延迟）。 */
    toleranceMs: 5_000,
  },
  sync: {
    /** 还拿不到 cadence_s（无数据 / 出错）时的轮询间隔。 */
    fallbackPollMs: 30_000,
    /** 实时通道断开 / 不可用期间的轮询间隔上限（正常时按 cadence_s 轮询）。 */
    streamDownPollMs: 60_000,
    backoff: { baseMs: 1_000, maxMs: 30_000, jitter: 0.2 },
    /** 页面隐藏满这么久后只同步提醒要用的块；回到前台立刻恢复并对账。 */
    backgroundAfterMs: 60_000,
    /** 在后台时每 backgroundAfterMs 记一拍；离上一拍这么久，说明电脑休眠过，醒来先对账。 */
    suspendedAfterMs: 180_000,
    /** 订阅信息（设备数、到期日）的刷新间隔。 */
    meRefreshMs: 300_000,
  },
  alerts: {
    /** 提示音：依次响的几个音（Hz）、每个音的时长与间隔（秒）、音量（0–1）。 */
    beep: { freqsHz: [880, 1175], toneS: 0.12, gapS: 0.05, gain: 0.08 },
    /**
     * 几个标签页共用的锁：拿到它的那个负责出声。
     * 旧版页面读不懂新契约时仍会占着这把锁：下次改哨兵契约时换个锁名，或把哨兵与到价分成两把锁。
     */
    soundLock: "cd.sentinel.sound",
  },
  priceAlerts: {
    /** 到价提醒最多存几条（含已触发的）。 */
    max: 20,
    /** 价位离现价超过这么多倍（或不到几分之一）多半是位数填错，不收。 */
    maxRatio: 10,
    /** 一次到价最多弹几条浏览器通知，多出来的合成一条汇总。 */
    notifyMaxPerBatch: 3,
    /** 页面上的到价提示最多列几条。 */
    noticeMax: 3,
    /** 别的标签页发现到价时本页帮着响一声；发现已过去这么久就不响了。 */
    soundMaxLagMs: 15_000,
  },
  terminal: {
    /** P1 只跑 BTC；标的代号与契约里的 symbol 一致。 */
    symbol: "BTC",
    price: {
      /** 价格超过这么久没更新显示「价格延迟」。 */
      staleMs: 10_000,
      /** SSE 没在送价时，兜底接口的轮询间隔。 */
      pollMs: 5_000,
      /** 重新判断价格是否延迟的间隔。 */
      tickMs: 1_000,
    },
    ladder: {
      /** 可选步长（美元），从细到粗；不会细于服务端的 bucket_usd。 */
      steps: [100, 250, 500, 1000],
      /** 价格跨度 ÷ 步长 不超过这么多档时选用该步长，否则换更粗的。 */
      maxSpanRows: 48,
      /** 每桶每侧最多显示几条。 */
      perSideMax: 5,
      /** 本机最多记住多少个关掉的类别。 */
      savedOffMax: 100,
    },
    /** GEX 柱图横轴最多标几个行权价。 */
    gexMaxTicks: 8,
    sameWindow: {
      /** 净买入占同时段成交量不到这个比例时，写「买卖差不多」而不分方向（自定基线）。 */
      evenShare: 0.01,
    },
    macro: {
      /** KPI 条上的宏观倒计时：高重要度事件离公布不到这么久才出现。 */
      kpiWindowMs: 86_400_000,
    },
    range: {
      /** 位置条在箱体两侧各留出多少（占箱宽的百分比）来画探出箱外的现价；再远就贴边显示。 */
      overflowPct: 20,
    },
    sentinels: {
      /** 新到的事件高亮多久。 */
      highlightMs: 60_000,
      /** 提示音与浏览器通知只对这个严重度及以上的新事件生效（高亮不受限）。 */
      alertMinSeverity: "warn" as Severity,
      /** 一轮新事件最多弹几条浏览器通知，多出来的合成一条汇总。 */
      notifyMaxPerBatch: 3,
      /** 记住多少个见过的事件 id，用来判断哪些是新事件。 */
      seenMax: 400,
      /**
       * 事件发生超过这么久才第一次见到的，不算新事件：不高亮、不响、不弹通知
       * （服务重启补算或重建时会一次带出一批历史事件）。
       */
      freshMaxAgeMs: 600_000,
    },
  },
  squeeze: {
    oiSurgeTopN: 18,
    powderKegTopN: 20,
    /** 「S 级」「A 级」对应的阶段。 */
    gradeS: "STEALTH" as StageCode,
    gradeA: "IGNITE" as StageCode,
    /** 信号列表一次最多渲染多少行（其余折叠）。 */
    signalPageSize: 50,
    minScoreStep: 5,
  },
} as const;

export interface HealthFactors {
  readonly delayedFactor: number;
  readonly staleFactor: number;
}
