import { useCallback, useRef, useState } from "react";
import { createPortal } from "react-dom";

import { PriceAlertDrawer } from "./PriceAlertDrawer.tsx";
import { isFired } from "./priceAlertModel.ts";
import { usePriceAlerts } from "./priceAlertsContext.ts";
import { PAGE_ONLY_TEXT } from "./priceAlertText.ts";

/** 现价旁的入口：带还在等的条数，点开管理抽屉。历史回放时停用。 */
export function PriceAlertEntry() {
  const { alerts, locked } = usePriceAlerts();
  const [open, setOpen] = useState(false);
  const openRef = useRef<HTMLButtonElement>(null);
  const close = useCallback((): void => {
    setOpen(false);
    openRef.current?.focus();
  }, []);
  const waiting = alerts.filter((alert) => !isFired(alert)).length;
  return (
    <>
      <button
        ref={openRef}
        type="button"
        className="btn btn--mini"
        aria-haspopup="dialog"
        disabled={locked !== null}
        title={locked ?? `价格到了你设的价位时提醒一次；${PAGE_ONLY_TEXT}`}
        onClick={() => {
          setOpen(true);
        }}
      >
        到价提醒{waiting === 0 ? "" : ` ${waiting}`}
      </button>
      {/* 挂到 body 上：抽屉不该继承 KPI 格子里的字号与换行规则。 */}
      {open && locked === null ? createPortal(<PriceAlertDrawer onClose={close} />, document.body) : null}
    </>
  );
}
