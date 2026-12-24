import { useState } from "react";

import { useLivePrice } from "../../app/hooks.ts";
import { Pct } from "../../components/Num.tsx";
import { distPct } from "../../lib/formatMarket.ts";
import { isFired } from "./priceAlertModel.ts";
import type { FiredAlert, PriceAlert } from "./priceAlertModel.ts";
import { usePriceAlerts } from "./priceAlertsContext.ts";
import type { AddOutcome } from "./priceAlertsContext.ts";
import { firedText, foundText, rejectText, targetText } from "./priceAlertText.ts";

function RemoveButton({ alert }: { readonly alert: PriceAlert }) {
  const { remove } = usePriceAlerts();
  return (
    <button
      type="button"
      className="btn btn--mini"
      aria-label={`删除：${targetText(alert)}`}
      onClick={() => {
        remove(alert.id);
      }}
    >
      删除
    </button>
  );
}

function WaitingRow({ alert, price }: { readonly alert: PriceAlert; readonly price: number | null }) {
  return (
    <li className="palert__item">
      <span className="palert__what">
        <strong className="num">{targetText(alert)}</strong>
        <span className="palert__sub">
          距现价 <Pct value={distPct(alert.target, price)} />
        </span>
        {alert.note === null ? null : <span className="palert__sub">{alert.note}</span>}
      </span>
      <RemoveButton alert={alert} />
    </li>
  );
}

function FiredRow({ alert }: { readonly alert: FiredAlert }) {
  const { add } = usePriceAlerts();
  // 设成了这一行就换到「等待中」；还留在这里就是没设成，得说为什么。
  const [outcome, setOutcome] = useState<AddOutcome>(null);
  const rejected = rejectText(outcome);
  const facts = [firedText(alert.fired), foundText(alert.fired.found)].filter((part) => part !== null);
  return (
    <li className="palert__item">
      <span className="palert__what">
        <strong className="num">{targetText(alert)}</strong>
        {alert.note === null ? null : <span className="palert__sub">{alert.note}</span>}
        <span className="palert__sub palert__sub--line">{facts.join("；")}</span>
        {rejected === null ? null : (
          <span className="palert__sub palert__sub--line" role="alert">
            {rejected}
          </span>
        )}
      </span>
      <button
        type="button"
        className="btn btn--mini"
        aria-label={`再设一次：${targetText(alert)}`}
        title="按现在的价格重新决定等涨到还是等跌到"
        onClick={() => {
          setOutcome(add(alert.target, alert.note));
        }}
      >
        再设一次
      </button>
      <RemoveButton alert={alert} />
    </li>
  );
}

/** 全部提醒：还在等的按价位从高到低，触发过的按时间从近到远。 */
export function PriceAlertList() {
  const { alerts, clearFired } = usePriceAlerts();
  const { price } = useLivePrice();
  const waiting = [...alerts.filter((alert) => !isFired(alert))].sort((a, b) => b.target - a.target);
  const fired = [...alerts.filter(isFired)].sort((a, b) => b.fired.ms - a.fired.ms || b.target - a.target);
  if (alerts.length === 0) {
    return <p className="tone-na">还没有提醒。在上面填一个价位，或者在价格梯度图里点开一个条目来设。</p>;
  }
  return (
    <>
      {waiting.length === 0 ? null : (
        <section className="palert__sec">
          <h3 className="palert__title">等待中</h3>
          <ul aria-label="等待中">
            {waiting.map((alert) => (
              <WaitingRow key={alert.id} alert={alert} price={price} />
            ))}
          </ul>
        </section>
      )}
      {fired.length === 0 ? null : (
        <section className="palert__sec">
          <div className="palert__row">
            <h3 className="palert__title">已触发，不会再提醒</h3>
            <button type="button" className="btn btn--mini" onClick={clearFired}>
              清掉已触发的
            </button>
          </div>
          <ul aria-label="已触发">
            {fired.map((alert) => (
              <FiredRow key={alert.id} alert={alert} />
            ))}
          </ul>
        </section>
      )}
    </>
  );
}
