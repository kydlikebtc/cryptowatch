import { createLogger } from "./logger.ts";

const log = createLogger("lib.serverClock");

export interface ServerClockOptions {
  readonly localNowMs: () => number;
  /** 偏差不超过这么多就当本地时钟是准的（样本只有秒级精度，还叠加网络延迟）。 */
  readonly toleranceMs: number;
}

export interface ServerClock {
  /** 记一个样本：刚从服务端拿到的「服务端此刻」。 */
  readonly observe: (serverMs: number) => void;
  /** 按服务端时钟校正后的当前时间。数据年龄一律用它算，不直接用本地时钟。 */
  readonly nowMs: () => number;
  /** 当前采用的校正量（服务端 − 本地）；未校正时为 0。 */
  readonly offsetMs: () => number;
}

/**
 * 估计本地时钟相对服务端的偏差。
 * 数据的生成时刻是服务端时钟，「数据多旧」如果拿本地时钟去减，本地时钟不准就会误报过期，
 * 或者更糟——该报的不报。这里用最近一个样本的差值校正。
 */
export function createServerClock(options: ServerClockOptions): ServerClock {
  const { localNowMs, toleranceMs } = options;
  let offset = 0;

  const observe = (serverMs: number): void => {
    if (!Number.isFinite(serverMs) || serverMs <= 0) return;
    const raw = serverMs - localNowMs();
    const next = Math.abs(raw) > toleranceMs ? raw : 0;
    // 只在「有无校正」变化或校正量明显变化时记日志，避免每个响应刷一条。
    if ((next === 0) !== (offset === 0) || Math.abs(next - offset) > toleranceMs) {
      log.warn("clock.skew_changed", { offsetMs: next, previousOffsetMs: offset, toleranceMs });
    }
    offset = next;
  };

  return { observe, nowMs: () => localNowMs() + offset, offsetMs: () => offset };
}
