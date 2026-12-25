import type { StageCode } from "../../contract/index.ts";

/** 妖币提醒的可调参数。阶段的名字与重复间隔不在这里：它们随数据里的规则下发。 */
export const SQUEEZE_ALERTS_CONFIG = {
  /**
   * 可以选的阶段。不含「观察」：它是没进入其它阶段时的归处，服务端也不把它记成信号。
   */
  stages: ["STEALTH", "IGNITE", "PUMPING", "WASHOUT"] satisfies readonly StageCode[],
  /** 第一次打开时替用户选好的阶段。 */
  defaultStages: ["STEALTH", "IGNITE"] satisfies readonly StageCode[],
  /** 最多关注几个标的。 */
  watchMax: 30,
  /** 标的代号最长多少个字。 */
  symMaxChars: 20,
  /** 一次最多弹几条浏览器通知，多出来的合成一条汇总。 */
  notifyMaxPerBatch: 3,
  /** 断线或休眠期间错过的变化，恢复后补提醒；早于这么久的只记为见过。 */
  lateMaxMs: 6 * 3_600_000,
  /** 刚打开提醒的这一小会儿里开始对账，说明手上的是旧数据，基线要等对账完重建。 */
  startingMs: 1_000,
  /** 记住多少条见过的变化，用来判断哪些是新的。 */
  seenMax: 2_000,
  ledger: {
    /** 几个标签页商量「这条提醒过没有」时用的锁。 */
    lock: "cd.squeeze.alert",
    /** 等不到锁就不等了：宁可偶尔多弹一次，也不能漏。 */
    lockTimeoutMs: 2_000,
    /** 写完记录后多拿一会儿锁：别的标签页要过一小会儿才读得到新写的内容。 */
    settleMs: 150,
    /** 记录留多久、最多留几条。比补提醒的时限长就够用。 */
    keepMs: 24 * 3_600_000,
    max: 400,
  },
} as const;
