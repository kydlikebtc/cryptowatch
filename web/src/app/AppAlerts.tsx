import type { ReactNode } from "react";

import { AlertOutputProvider } from "../features/alerts/AlertOutputProvider.tsx";
import { PriceAlertsProvider } from "../features/price-alerts/PriceAlertsProvider.tsx";
import { SqueezeAlertsProvider } from "../features/squeeze-alerts/SqueezeAlertsProvider.tsx";
import { SentinelAlertsProvider } from "../features/terminal/sentinels/SentinelAlertsProvider.tsx";

/**
 * 登录后所有页面共用的提醒层：一个出口（提示音 / 通知），里面放各种提醒来源。
 * 在页面框架外面：切页面、单张卡片出错都不影响它。新的提醒来源加在 AlertOutputProvider 里面。
 */
export function AppAlerts({ children }: { readonly children: ReactNode }) {
  return (
    <AlertOutputProvider>
      <PriceAlertsProvider>
        <SqueezeAlertsProvider>
          <SentinelAlertsProvider>{children}</SentinelAlertsProvider>
        </SqueezeAlertsProvider>
      </PriceAlertsProvider>
    </AlertOutputProvider>
  );
}
