import { usePageScope } from "../../app/pageScope.ts";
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

/** 顶栏下方的健康告警条：只汇总当前页面用到的块。没有告警时只留一个空容器。 */
export function HealthBanner() {
  const page = usePageScope();
  return (
    <div className="health" data-testid="health-banner">
      {page?.id === "squeeze" ? <SqueezeAlerts /> : null}
      {page?.id === "terminal" ? <TerminalAlerts /> : null}
    </div>
  );
}
