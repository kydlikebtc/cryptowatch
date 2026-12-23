import { useEffect, useState } from "react";

import { usePrefs } from "../../../app/prefsContext.ts";
import { APP_CONFIG } from "../../../config.ts";
import type { SentinelEvent } from "../../../contract/index.ts";
import { createLogger } from "../../../lib/logger.ts";
import { createBeeper, notifyPermission, requestNotifyPermission, showNotification } from "./alerts.ts";
import type { Beeper, NotifyPermission } from "./alerts.ts";
import { planAlerts } from "./sentinelModel.ts";

const log = createLogger("sentinels.alerts");

const MESSAGES = {
  soundUnsupported: "这个浏览器不支持网页提示音，开关保持关闭。",
  notifyUnsupported: "这个浏览器不支持网页通知（或页面不在安全连接下），开关保持关闭。",
  notifyDenied: "浏览器没有授予通知权限，开关已关闭。需要时请先在浏览器的网站设置里允许本站发通知，再回来打开。",
  notifyDismissed: "没有拿到通知权限（授权弹窗被关掉了），开关已关闭。需要时再点一次。",
} as const;

export interface AlertSwitch {
  readonly on: boolean;
  readonly toggle: () => void;
}

export interface SentinelAlerts {
  readonly sound: AlertSwitch;
  readonly notify: AlertSwitch;
  /** 开关没能打开时给用户的说明；没有为 null。 */
  readonly message: string | null;
  /** 一轮新事件到达时调用：按两个开关的状态响提示音 / 弹通知。 */
  readonly fire: (fresh: readonly SentinelEvent[]) => void;
}

function deniedMessage(permission: NotifyPermission): string {
  if (permission === "unsupported") return MESSAGES.notifyUnsupported;
  return permission === "denied" ? MESSAGES.notifyDenied : MESSAGES.notifyDismissed;
}

/** 提示音开着时，用户第一次点击 / 按键就把音频上下文解锁（上次会话里打开的开关，这次还没有手势）。 */
function useUnlockOnGesture(beeper: Beeper, enabled: boolean): void {
  useEffect(() => {
    if (!enabled) return undefined;
    const unlock = (): void => {
      beeper.unlock(false);
    };
    window.addEventListener("pointerdown", unlock, { once: true });
    window.addEventListener("keydown", unlock, { once: true });
    return () => {
      window.removeEventListener("pointerdown", unlock);
      window.removeEventListener("keydown", unlock);
    };
  }, [beeper, enabled]);
}

type SetMessage = (message: string | null) => void;

/** 提示音开关。打开发生在点击手势里：创建 / 恢复音频上下文并试听一声。 */
function useSoundSwitch(setMessage: SetMessage): AlertSwitch & { readonly beeper: Beeper } {
  const { prefs, setSentinelAlert } = usePrefs();
  const [beeper] = useState(() => createBeeper(APP_CONFIG.terminal.sentinels.beep));
  const on = prefs.sentinelSound;
  useUnlockOnGesture(beeper, on);
  useEffect(
    () => () => {
      beeper.close();
    },
    [beeper],
  );
  const toggle = (): void => {
    if (on) {
      setSentinelAlert("sentinelSound", false);
      return;
    }
    const supported = beeper.unlock(true);
    log.info("sound.toggle", { on: supported });
    setMessage(supported ? null : MESSAGES.soundUnsupported);
    if (supported) setSentinelAlert("sentinelSound", true);
  };
  return { on, toggle, beeper };
}

/**
 * 浏览器通知开关。权限只在用户点开关时才向浏览器请求；没拿到权限时开关回落并说明原因。
 * 偏好里开着但权限已被收回时，开关按「关」显示。
 */
function useNotifySwitch(setMessage: SetMessage): AlertSwitch {
  const { prefs, setSentinelAlert } = usePrefs();
  const [permission, setPermission] = useState<NotifyPermission>(() => notifyPermission());
  const on = prefs.sentinelNotify && permission === "granted";
  const enable = async (): Promise<void> => {
    const current = notifyPermission();
    // 只有还没问过（default）才请浏览器弹窗；已经拒绝过的不会再弹，直接说明怎么改。
    const result = current === "default" ? await requestNotifyPermission() : current;
    log.info("notify.toggle", { before: current, result });
    setPermission(result);
    setSentinelAlert("sentinelNotify", result === "granted");
    setMessage(result === "granted" ? null : deniedMessage(result));
  };
  const toggle = (): void => {
    if (on) {
      setSentinelAlert("sentinelNotify", false);
      return;
    }
    void enable();
  };
  return { on, toggle };
}

/** 哨兵新事件的两种提醒：提示音与浏览器通知。两个开关默认关、偏好存本地。 */
export function useSentinelAlerts(): SentinelAlerts {
  const [message, setMessage] = useState<string | null>(null);
  const { beeper, ...sound } = useSoundSwitch(setMessage);
  const notify = useNotifySwitch(setMessage);
  const fire = (fresh: readonly SentinelEvent[]): void => {
    const { alertMinSeverity: minSeverity, notifyMaxPerBatch: maxNotifications } = APP_CONFIG.terminal.sentinels;
    const plan = planAlerts(fresh, { sound: sound.on, notify: notify.on, minSeverity, maxNotifications });
    const played = plan.sound ? beeper.play() : false;
    const shown = plan.notifications.filter(showNotification).length;
    log.info("sentinel.alert", {
      fresh: fresh.length,
      soundOn: sound.on,
      notifyOn: notify.on,
      played,
      planned: plan.notifications.length,
      shown,
    });
  };
  return { sound, notify, message, fire };
}
