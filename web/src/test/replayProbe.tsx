import { useEffect } from "react";
import { useLocation, useNavigate } from "react-router";
import type { NavigateFunction } from "react-router";

import { useBlock, useLivePrice } from "../app/hooks.ts";
import { usePrefs } from "../app/prefsContext.ts";
import { useServices } from "../app/servicesContext.ts";

/** 把内部状态摆到屏幕上，方便断言。 */
export function Probe({ onServices }: { readonly onServices: (nowMs: number) => void }) {
  const market = useBlock("market");
  const live = useLivePrice();
  const { nowMs } = useServices();
  const { prefs } = usePrefs();
  const location = useLocation();
  useEffect(() => {
    onServices(nowMs());
  });
  return (
    <dl>
      <dd data-testid="status">{market.status}</dd>
      <dd data-testid="price">{String(live.price)}</dd>
      <dd data-testid="freshness">{live.freshness}</dd>
      <dd data-testid="alerts">{`${prefs.sentinelSound}/${prefs.sentinelNotify}`}</dd>
      <dd data-testid="url">{`${location.pathname}${location.search}`}</dd>
    </dl>
  );
}

/** 把路由的跳转函数交出去，测试用它模拟浏览器的前进 / 后退。 */
export function NavigateGrabber({ onReady }: { readonly onReady: (navigate: NavigateFunction) => void }) {
  const current = useNavigate();
  useEffect(() => {
    onReady(current);
  }, [current, onReady]);
  return null;
}
