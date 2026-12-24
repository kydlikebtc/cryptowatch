import { useState } from "react";

import { usePrefs } from "../../app/prefsContext.ts";
import { useAlertOutput } from "./alertOutputContext.ts";

/** 静音之前开着哪些，恢复时照原样打开。 */
interface Muted {
  readonly sound: boolean;
  readonly notify: boolean;
}

/**
 * 顶栏里的提醒状态：开着提醒时在任何页面都看得见，点一下全部静音，再点恢复。
 * 从没开过、或在历史回放里（本来就不提醒）时不显示。
 */
export function AlertStatus() {
  const { sound, notify, soundBlocked } = useAlertOutput();
  const { alertsLocked } = usePrefs();
  const [muted, setMuted] = useState<Muted | null>(null);
  const on = sound.on || notify.on;
  if (alertsLocked !== null || (!on && muted === null)) return null;
  const toggle = (): void => {
    if (on) setMuted({ sound: sound.on, notify: notify.on });
    if (on ? sound.on : muted?.sound === true) sound.toggle();
    if (on ? notify.on : muted?.notify === true) notify.toggle();
  };
  const kinds = [...(sound.on ? ["提示音"] : []), ...(notify.on ? ["浏览器通知"] : [])].join("、");
  return (
    <span className="alert-status">
      <button
        type="button"
        className="btn btn--ghost btn--mini"
        title={on ? `已打开${kinds}，在哪个页面都会提醒。点一下全部静音` : "点一下恢复提醒"}
        onClick={toggle}
      >
        {on ? "提醒开" : "提醒已关"}
      </button>
      {soundBlocked === null ? null : <span className="live live--warn">{soundBlocked}</span>}
    </span>
  );
}
