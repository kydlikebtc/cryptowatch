import "./price-alerts.css";

import { useId } from "react";

import { APP_CONFIG } from "../../config.ts";
import { isFired } from "./priceAlertModel.ts";
import { usePriceAlerts } from "./priceAlertsContext.ts";
import { firedText, foundText, targetText } from "./priceAlertText.ts";

/**
 * 到价后在页面右下角列出来，点「知道了」才收起：提示音与通知都没开、或人不在电脑前时也不会错过。
 * 在哪个页面都显示；历史回放里不显示（那时屏幕上是历史价格）。
 */
export function PriceAlertNotice() {
  const headingId = useId();
  const { alerts, locked, markSeen } = usePriceAlerts();
  const unseen = alerts.filter(isFired).filter((alert) => !alert.fired.seen);
  if (locked !== null || unseen.length === 0) return null;
  const shown = unseen.slice(0, APP_CONFIG.priceAlerts.noticeMax);
  const rest = unseen.length - shown.length;
  return (
    <section className="pnotice" role="alert" aria-labelledby={headingId}>
      <div className="pnotice__head">
        <strong id={headingId}>到价</strong>
        <button type="button" className="btn btn--mini" onClick={markSeen}>
          知道了
        </button>
      </div>
      <ul className="pnotice__list">
        {shown.map((alert) => (
          <li key={alert.id}>
            <strong>
              {APP_CONFIG.terminal.symbol} {targetText(alert)}
            </strong>
            {alert.note === null ? null : <span> · {alert.note}</span>}
            <p className="pnotice__detail">
              {[firedText(alert.fired), foundText(alert.fired.found)].filter((part) => part !== null).join("；")}
            </p>
          </li>
        ))}
      </ul>
      {rest > 0 ? <p className="pnotice__detail">另有 {rest} 条也到价了，见终端页现价旁的「到价提醒」。</p> : null}
    </section>
  );
}
