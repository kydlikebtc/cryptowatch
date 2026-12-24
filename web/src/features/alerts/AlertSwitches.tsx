import { usePrefs } from "../../app/prefsContext.ts";
import { useAlertOutput } from "./alertOutputContext.ts";
import type { AlertSwitch } from "./alertOutputContext.ts";

interface SwitchProps {
  readonly label: string;
  readonly title: string;
  readonly state: AlertSwitch;
  readonly disabled: boolean;
}

function Switch({ label, title, state, disabled }: SwitchProps) {
  return (
    <button
      type="button"
      className="swt"
      role="switch"
      aria-checked={state.on}
      title={title}
      disabled={disabled}
      onClick={state.toggle}
    >
      <span className="swt__knob" aria-hidden="true" />
      {label}
    </button>
  );
}

export interface AlertSwitchesProps {
  /** 这组开关管什么的提醒（读屏用）。 */
  readonly label: string;
  readonly soundTitle: string;
  readonly notifyTitle: string;
}

/**
 * 提示音与浏览器通知两个开关，默认都关；全站只有这一对，放在哪里都是同一份状态。
 * 出不了声时紧跟着说明；历史回放期间停用并写明原因。
 */
export function AlertSwitches({ label, soundTitle, notifyTitle }: AlertSwitchesProps) {
  const { sound, notify, soundBlocked } = useAlertOutput();
  const { alertsLocked } = usePrefs();
  const disabled = alertsLocked !== null;
  return (
    <div className="sfeed__alerts" role="group" aria-label={label}>
      <Switch label="提示音" title={soundTitle} state={sound} disabled={disabled} />
      {soundBlocked === null ? null : <span className="sfeed__blocked">{soundBlocked}</span>}
      <Switch label="浏览器通知" title={notifyTitle} state={notify} disabled={disabled} />
      {alertsLocked === null ? null : <span className="sfeed__locked tone-na">{alertsLocked}</span>}
    </div>
  );
}
