import "./price-alerts.css";

import { useState } from "react";
import type { MouseEvent } from "react";

import { fmtLevel } from "../../lib/formatMarket.ts";
import { useAlertOutput } from "../alerts/alertOutputContext.ts";
import { isFired, roundTarget } from "./priceAlertModel.ts";
import { usePriceAlerts } from "./priceAlertsContext.ts";
import type { AddOutcome } from "./priceAlertsContext.ts";
import { PAGE_ONLY_TEXT, QUIET_TEXT, rejectText, targetText } from "./priceAlertText.ts";

export interface LevelAlertProps {
  readonly price: number;
  /** 条目的名字，记在提醒上：到价时知道是哪个价位。 */
  readonly label: string;
}

/** 梯度图条目明细底部的一行：把这个价位设成到价提醒，或取消。历史回放时停用。 */
export function LevelAlert({ price, label }: LevelAlertProps) {
  const { alerts, locked, add, remove } = usePriceAlerts();
  const { sound, notify } = useAlertOutput();
  const [outcome, setOutcome] = useState<AddOutcome>(null);
  const target = roundTarget(price);
  const waiting = locked === null ? alerts.find((alert) => !isFired(alert) && alert.target === target) : undefined;
  const quiet = sound.on || notify.on ? "" : QUIET_TEXT;
  const onClick = (event: MouseEvent): void => {
    // 双击的第二下不算：否则设好又立刻取消了。
    if (event.detail > 1) return;
    if (waiting === undefined) setOutcome(add(target, label));
    else remove(waiting.id);
  };
  // 设好与没设好共用一个按钮、一行说明：键盘焦点留在原处，读屏能念到变化。
  return (
    <div className="levelalert">
      <button type="button" className="btn btn--mini" disabled={locked !== null} onClick={onClick}>
        {waiting === undefined ? `到 ${fmtLevel(target)} 提醒我` : "取消提醒"}
      </button>
      <p className="levelalert__note" role="status">
        {waiting === undefined
          ? (locked ?? rejectText(outcome) ?? `${PAGE_ONLY_TEXT}。`)
          : `已设：${targetText(waiting)} 时提醒一次。${PAGE_ONLY_TEXT}。${quiet}`}
      </p>
    </div>
  );
}
