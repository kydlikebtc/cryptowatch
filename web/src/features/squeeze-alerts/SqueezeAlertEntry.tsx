import { useCallback, useRef, useState } from "react";
import { createPortal } from "react-dom";

import type { SqueezeBlock } from "../../contract/index.ts";
import { SqueezeAlertDrawer } from "./SqueezeAlertDrawer.tsx";
import { useSqueezeAlerts } from "./squeezeAlertsContext.ts";
import { PAGE_ONLY_TEXT } from "./squeezeAlertText.ts";

/** 妖币页页头的入口：开着时写明「开」，点开管理抽屉。历史回放时停用。 */
export function SqueezeAlertEntry({ block }: { readonly block: SqueezeBlock }) {
  const { settings, locked } = useSqueezeAlerts();
  const [open, setOpen] = useState(false);
  const openRef = useRef<HTMLButtonElement>(null);
  const close = useCallback((): void => {
    setOpen(false);
    openRef.current?.focus();
  }, []);
  return (
    <>
      <button
        ref={openRef}
        type="button"
        className="btn btn--mini"
        aria-haspopup="dialog"
        disabled={locked !== null}
        title={locked ?? `标的进入你选的阶段、或关注的标的换阶段时提醒；${PAGE_ONLY_TEXT}`}
        onClick={() => {
          setOpen(true);
        }}
      >
        妖币提醒{settings.on ? " 开" : ""}
      </button>
      {open && locked === null ? createPortal(<SqueezeAlertDrawer block={block} onClose={close} />, document.body) : null}
    </>
  );
}
