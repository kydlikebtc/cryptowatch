import { useState } from "react";

import { useSession } from "../../app/sessionContext.ts";

/**
 * 已登录时又打开了带码链接：问一句是否切换，而不是悄悄换号。
 * 没有挂起的订阅码时不渲染任何东西。
 */
export function CodeSwitchPrompt() {
  const { state, switchToPendingCode, dismissPendingCode } = useSession();
  const [busy, setBusy] = useState(false);
  if (state.status !== "authed" || state.pendingCode === undefined) return null;
  const label = state.me?.label ?? "当前订阅";
  return (
    <section className="switch-prompt" role="region" aria-label="切换订阅">
      <p className="switch-prompt__text">
        当前已登录为「{label}」。你打开的链接里带有另一个订阅码，是否退出当前登录并切换到它？
      </p>
      <div className="switch-prompt__actions">
        <button
          type="button"
          className="btn btn--primary"
          disabled={busy}
          onClick={() => {
            setBusy(true);
            void switchToPendingCode();
          }}
        >
          切换
        </button>
        <button type="button" className="btn btn--ghost" disabled={busy} onClick={dismissPendingCode}>
          保持当前登录
        </button>
      </div>
    </section>
  );
}
