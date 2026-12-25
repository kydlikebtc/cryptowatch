import { use, useState } from "react";

import { currentSym } from "../squeeze/renamedSyms.ts";
import { SqueezeAlertsContext } from "./squeezeAlertsContext.ts";
import type { WatchReject } from "./squeezeAlertSettings.ts";
import { REJECT_TEXT } from "./squeezeAlertText.ts";

/** 标的明细里的「关注 / 不再关注」。只在妖币提醒开着时出现；历史回放、或没有提醒层时不出现。 */
export function WatchToggle({ sym: shown }: { readonly sym: string }) {
  // 关注名单按现名存；升级前的快照里可能还是旧代号。
  const sym = currentSym(shown);
  const api = use(SqueezeAlertsContext);
  const [reject, setReject] = useState<WatchReject | null>(null);
  if (api === null || !api.settings.on || api.locked !== null) return null;
  const watched = api.settings.watch.includes(sym);
  return (
    <p>
      <button
        type="button"
        className="btn btn--mini"
        aria-pressed={watched}
        title="关注后，它换到哪个阶段都会提醒"
        onClick={() => {
          if (watched) api.unwatch(sym);
          setReject(watched ? null : api.watch(sym));
        }}
      >
        {watched ? `已关注 ${sym}` : `关注 ${sym}`}
      </button>
      {reject === null ? null : <span role="status"> {REJECT_TEXT[reject]}</span>}
    </p>
  );
}
