import { useState } from "react";

import { usePrefs } from "../../app/prefsContext.ts";
import { InfoTip } from "../../components/InfoTip.tsx";
import { useAlertOutput } from "./alertOutputContext.ts";

/** 静音之前开着哪些，恢复时照原样打开。 */
interface Muted {
  readonly sound: boolean;
  readonly notify: boolean;
}

/** 开关没能打开、或被自动关掉时的一句短话，全文悬停或点一下可见；点 × 后各处的说明一起收起。 */
function MessageNote() {
  const { message, messageBrief, clearMessage } = useAlertOutput();
  if (message === null) return null;
  return (
    <span className="alert-status__note">
      <span className="live live--warn" role="status" title={message}>
        <InfoTip text={message} title={message}>
          {messageBrief}
        </InfoTip>
      </span>
      <button type="button" className="btn btn--ghost btn--mini" aria-label="收起这句说明" onClick={clearMessage}>
        ×
      </button>
    </span>
  );
}

/**
 * 顶栏里的提醒状态：开着提醒时在任何页面都看得见，点一下全部静音，再点恢复；提醒开不了、或被自动关掉时说明原因。
 * 从没开过、或在历史回放里（本来就不提醒，回放横幅会说明）时不显示。
 */
export function AlertStatus() {
  const { sound, notify, message, soundBlocked } = useAlertOutput();
  const { alertsLocked } = usePrefs();
  const [muted, setMuted] = useState<Muted | null>(null);
  const on = sound.on || notify.on;
  const switchable = on || muted !== null;
  if (alertsLocked !== null || (!switchable && message === null)) return null;
  const toggle = (): void => {
    if (on) setMuted({ sound: sound.on, notify: notify.on });
    if (on ? sound.on : muted?.sound === true) sound.toggle();
    if (on ? notify.on : muted?.notify === true) notify.toggle();
  };
  const kinds = [...(sound.on ? ["提示音"] : []), ...(notify.on ? ["浏览器通知"] : [])].join("、");
  return (
    <span className="alert-status">
      {switchable ? (
        <button
          type="button"
          className="btn btn--ghost btn--mini"
          title={on ? `已打开${kinds}，在哪个页面都会提醒。点一下全部静音` : "点一下恢复提醒"}
          onClick={toggle}
        >
          {on ? "提醒开" : "提醒已关"}
        </button>
      ) : null}
      <MessageNote />
      {soundBlocked === null ? null : <span className="live live--warn">{soundBlocked}</span>}
    </span>
  );
}
