import { useNow } from "../../app/hooks.ts";
import { usePageScope } from "../../app/pageScope.ts";
import { ErrorBoundary } from "../../components/ErrorBoundary.tsx";
import { APP_CONFIG } from "../../config.ts";
import type { AlertLevel, HealthAlert } from "./health.ts";
import { useSqueezeAlerts, useTerminalAlerts } from "./useHealthAlerts.ts";

const LEVEL_TEXT: Readonly<Record<AlertLevel, string>> = {
  danger: "严重",
  warn: "注意",
  info: "提示",
};

function AlertItems({ alerts }: { readonly alerts: readonly HealthAlert[] }) {
  return alerts.map((alert) => (
    <div
      key={alert.id}
      className={`health__item health__item--${alert.level}`}
      role={alert.level === "danger" ? "alert" : "status"}
    >
      <span className="health__level">{LEVEL_TEXT[alert.level]}</span>
      <strong className="health__title">{alert.title}</strong>
      <span className="health__detail">{alert.detail}</span>
    </div>
  ));
}

/** 各页面的告警各自成一个组件：只有挂载的那个会订阅它的块。 */
function SqueezeAlerts() {
  return <AlertItems alerts={useSqueezeAlerts()} />;
}

function TerminalAlerts() {
  return <AlertItems alerts={useTerminalAlerts()} />;
}

const BANNER_BROKEN: HealthAlert = {
  id: "banner:broken",
  kind: "notice",
  level: "warn",
  title: "告警条显示出错",
  detail: "数据是否延迟或过期，请看各卡片右上角的标记。",
};

/** 顶栏下方的健康告警条：只汇总当前页面用到的块。没有告警时只留一个空容器。自己出错时每隔一拍再试一次。 */
export function HealthBanner() {
  const page = usePageScope();
  const nowMs = useNow(APP_CONFIG.health.tickMs);
  return (
    <div className="health" data-testid="health-banner">
      <ErrorBoundary area="health" resetKey={nowMs} fallback={() => <AlertItems alerts={[BANNER_BROKEN]} />}>
        {page?.id === "squeeze" ? <SqueezeAlerts /> : null}
        {page?.id === "terminal" ? <TerminalAlerts /> : null}
      </ErrorBoundary>
    </div>
  );
}
