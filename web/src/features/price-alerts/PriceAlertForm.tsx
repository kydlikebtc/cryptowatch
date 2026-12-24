import { useId, useState } from "react";

import { useLivePrice } from "../../app/hooks.ts";
import { APP_CONFIG } from "../../config.ts";
import { fmtPct, fmtPrice } from "../../lib/format.ts";
import { distPct } from "../../lib/formatMarket.ts";
import { checkTarget, parseTarget } from "./priceAlertModel.ts";
import type { PriceAlert } from "./priceAlertModel.ts";
import { usePriceAlerts } from "./priceAlertsContext.ts";
import { REJECT_TEXT, rejectText, targetText } from "./priceAlertText.ts";

const NEED_NUMBER = "请填一个价位，例如 100000。";

/** 边填边说：这个价位会怎么提醒，或者为什么不能用。还没填时不说。 */
function preview(raw: string, alerts: readonly PriceAlert[], price: number | null): string | null {
  if (raw.trim() === "") return null;
  const target = parseTarget(raw);
  if (target === null) return NEED_NUMBER;
  const reason = checkTarget(alerts, target, price, APP_CONFIG.priceAlerts);
  const dist = distPct(target, price);
  if (reason !== null || dist === null) return REJECT_TEXT[reason ?? "no_price"];
  const side = dist > 0 ? "up" : "down";
  const far = fmtPct(Math.abs(dist), { signed: false });
  return `比现价${side === "up" ? "高" : "低"} ${far}，${targetText({ side, target })} 时提醒一次。`;
}

function NowPrice() {
  const { price, freshness } = useLivePrice();
  return (
    <p className="palert__now">
      {APP_CONFIG.terminal.symbol} 现价 <strong className="num">{fmtPrice(price)}</strong>{" "}
      {freshness === "delayed" ? <span className="ptag ptag--delayed">价格延迟</span> : null}
    </p>
  );
}

/** 填一个价位来设提醒。 */
export function PriceAlertForm() {
  const { alerts, add } = usePriceAlerts();
  const { price } = useLivePrice();
  const [raw, setRaw] = useState("");
  const [failed, setFailed] = useState<string | null>(null);
  const hintId = useId();
  const submit = (): void => {
    const target = parseTarget(raw);
    const reason = target === null ? NEED_NUMBER : rejectText(add(target));
    if (reason === null) setRaw("");
    setFailed(reason);
  };
  return (
    <form
      className="palert__form"
      onSubmit={(event) => {
        event.preventDefault();
        submit();
      }}
    >
      <NowPrice />
      <div className="palert__row">
        <label className="field">
          <span className="field__label">提醒价位（美元）</span>
          <input
            className="field__input palert__input num"
            type="text"
            inputMode="decimal"
            autoComplete="off"
            aria-describedby={hintId}
            value={raw}
            onChange={(event) => {
              setRaw(event.target.value);
              setFailed(null);
            }}
          />
        </label>
        <button type="submit" className="btn btn--primary">
          添加
        </button>
      </div>
      {/* 预告里的百分比跟着实时价每秒变，不放进播报区：读屏只主动念没设成的原因。 */}
      <p className="palert__hint" id={hintId}>
        <span role="status">{failed}</span>
        {failed === null ? preview(raw, alerts, price) : null}
      </p>
    </form>
  );
}
