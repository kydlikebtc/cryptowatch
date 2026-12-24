import { useCallback } from "react";
import type { ReactNode } from "react";

import { APP_CONFIG } from "../../../config.ts";
import type { SentinelEvent } from "../../../contract/index.ts";
import { useAlertOutput } from "../../alerts/alertOutputContext.ts";
import { SentinelFreshContext } from "./sentinelFreshContext.ts";
import { planAlerts } from "./sentinelModel.ts";
import { useSentinelWatch } from "./useSentinelWatch.ts";

/**
 * 盯两个哨兵块：有新事件就提醒，并把正在高亮的事件 id 交给哨兵卡。
 * 在哪个页面都工作；块有没有在更新由订阅范围决定（见 app/pageScope.ts）。
 */
export function SentinelAlertsProvider({ children }: { readonly children: ReactNode }) {
  const { emit } = useAlertOutput();
  const onFresh = useCallback(
    (fresh: readonly SentinelEvent[]) => {
      const { alertMinSeverity: minSeverity, notifyMaxPerBatch: maxNotifications } = APP_CONFIG.terminal.sentinels;
      // 响不响、弹不弹由提醒出口按开关决定，这里只说「值得提醒的有哪些」。
      const plan = planAlerts(fresh, { sound: true, notify: true, minSeverity, maxNotifications });
      if (plan.sound) emit(plan);
    },
    [emit],
  );
  return <SentinelFreshContext value={useSentinelWatch(onFresh)}>{children}</SentinelFreshContext>;
}
