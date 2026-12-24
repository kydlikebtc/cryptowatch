import { createContext, use } from "react";

import type { PriceAlert, RejectReason } from "./priceAlertModel.ts";

/** 加一条提醒的结果：成了为 null，没成给原因（回放中为 locked）。 */
export type AddOutcome = RejectReason | "locked" | null;

export interface PriceAlertsApi {
  /** 全部提醒，新设的在前；几个标签页一致。 */
  readonly alerts: readonly PriceAlert[];
  /** 存进了浏览器；为 false 时关掉页面就没了。 */
  readonly saved: boolean;
  /** 现在不能设的原因（可直接展示）；正常为 null。历史回放期间价格是历史的，不判断也不让设。 */
  readonly locked: string | null;
  /** 从哪一刻开始盯实时价的：判断「很久没收到价」从它算起（见 priceStalledSince）。 */
  readonly watchedSinceMs: number;
  /** note 是价位的来历（梯度图条目的名字）。同一价位触发过的那条会被顶替。 */
  readonly add: (target: number, note?: string | null) => AddOutcome;
  readonly remove: (id: string) => void;
  /** 清掉触发过的。 */
  readonly clearFired: () => void;
  /** 用户看到了：页面上的到价提示收起来，几个标签页一起收。 */
  readonly markSeen: () => void;
}

export const PriceAlertsContext = createContext<PriceAlertsApi | null>(null);

export function usePriceAlerts(): PriceAlertsApi {
  const api = use(PriceAlertsContext);
  if (!api) throw new Error("usePriceAlerts 必须在 PriceAlertsProvider 内使用");
  return api;
}
