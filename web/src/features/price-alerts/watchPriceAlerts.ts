import type { PriceTick } from "../../contract/index.ts";
import type { PriceStore } from "../../data/price.ts";
import { createLogger } from "../../lib/logger.ts";
import { fireCrossed, hasCrossed, newlyFired } from "./priceAlertModel.ts";
import type { FiredAlert } from "./priceAlertModel.ts";
import type { PriceAlertStore } from "./priceAlertStore.ts";

const log = createLogger("priceAlerts.watch");

export interface WatchDeps {
  readonly alerts: PriceAlertStore;
  readonly prices: Pick<PriceStore, "getState" | "subscribe">;
  /** 上一条看过的价格。由调用方保管：停一阵再开始（历史回放）时，靠它知道中间断了多久。 */
  readonly last: { current: PriceTick | null };
  /** 相邻两条价格隔得比这更久，就算中间断过。 */
  readonly maxGapMs: number;
  readonly nowMs: () => number;
  /**
   * 有提醒刚触发。mine 为 false 表示是别的标签页发现的：
   * 通知由发现的那个弹，声音却可能轮到本页响（见 lib/tabLock.ts），所以也要告诉一声。
   */
  readonly onFired: (fired: readonly FiredAlert[], mine: boolean) => void;
}

/** 每来一条价格就看有没有到价；返回停止函数。放在 React 之外，不依赖渲染时机。 */
export function watchPriceAlerts({ alerts, prices, last, maxGapMs, nowMs, onFired }: WatchDeps): () => void {
  let known = alerts.getState().alerts;
  let mine = false;

  const onAlerts = (): void => {
    const now = alerts.getState().alerts;
    const fired = newlyFired(known, now);
    known = now;
    if (fired.length === 0) return;
    log.info("price_alert.fired", {
      mine,
      fired: fired.map((alert) => ({ id: alert.id, note: alert.note, ...alert.fired })),
    });
    onFired(fired, mine);
  };
  const onPrice = (): void => {
    const { tick } = prices.getState();
    const before = last.current;
    if (tick === null || tick === before) return;
    last.current = tick;
    if (!known.some((alert) => hasCrossed(alert, tick))) return;
    // 别的标签页可能已经触发或删掉了它：以存储里最新的一份为准。
    const latest = alerts.refresh();
    const next = fireCrossed(latest, { prev: before, tick, maxGapMs, nowMs: nowMs() });
    if (next === latest) return;
    mine = true;
    try {
      alerts.save(next);
    } finally {
      mine = false;
    }
  };

  const stopAlerts = alerts.subscribe(onAlerts);
  onPrice();
  const stopPrices = prices.subscribe(onPrice);
  return () => {
    stopPrices();
    stopAlerts();
  };
}
