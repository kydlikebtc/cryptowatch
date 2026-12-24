import { useEffect } from "react";

import { APP_CONFIG } from "../config.ts";
import { priceFreshness } from "../data/price.ts";
import type { PriceState } from "../data/price.ts";
import { useReplaying } from "../features/replay/replayContext.ts";
import { useServices } from "./servicesContext.ts";

const LIMITS = {
  staleMs: APP_CONFIG.terminal.price.staleMs,
  clockToleranceMs: APP_CONFIG.clock.toleranceMs,
};

/** 标题只显示整数价：标签页很窄，小数没有用。没有价格时返回 null。 */
function priceText(state: PriceState, nowMs: number): string | null {
  const freshness = priceFreshness(state, nowMs, LIMITS);
  if (state.tick === null || freshness === "none") return null;
  const price = Math.round(state.tick.price).toLocaleString("en-US");
  return freshness === "delayed" ? `延迟 ${price}` : price;
}

/**
 * 把现价写进浏览器标签页的标题，切到别的标签页也能看到。退出登录（卸载）时恢复原标题。
 *
 * 新价一到就写（最多每秒一次），不能只靠周期定时器：页面在后台时浏览器会把它压到每分钟一次，
 * 而那正是标题最有用的时候。周期定时器只用来补上被节流掉的最后一笔，并重新判断是否延迟。
 * 停价要按时标出来，另用一次性定时器：由新价触发、不首尾相接的定时器在后台不会被压到每分钟一次。
 * 只订阅、不登记为价格的使用者：没有价格卡片的页面不会因此开始轮询。
 */
export function usePriceTitle(): void {
  const { priceStore, nowMs } = useServices();
  const replaying = useReplaying();
  useEffect(() => {
    const original = document.title;
    const { minIntervalMs } = APP_CONFIG.priceTitle;
    // 节流按单调时钟算：nowMs 会随校时跳动，往回跳时标题会卡住。
    let changedAt = Number.NEGATIVE_INFINITY;
    const write = (): void => {
      const lead = replaying ? "回放" : priceText(priceStore.getState(), nowMs());
      const next = lead === null ? original : `${lead} · ${APP_CONFIG.productName}`;
      if (document.title === next) return;
      document.title = next;
      changedAt = performance.now();
    };
    let staleCheck: ReturnType<typeof setTimeout> | undefined;
    const armStaleCheck = (): void => {
      clearTimeout(staleCheck);
      staleCheck = setTimeout(write, LIMITS.staleMs + minIntervalMs);
    };
    write();
    armStaleCheck();
    const unsubscribe = priceStore.subscribe(() => {
      if (performance.now() - changedAt >= minIntervalMs) write();
      armStaleCheck();
    });
    const timer = setInterval(write, minIntervalMs);
    return () => {
      unsubscribe();
      clearInterval(timer);
      clearTimeout(staleCheck);
      document.title = original;
    };
  }, [nowMs, priceStore, replaying]);
}
