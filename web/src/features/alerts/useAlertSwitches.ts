import { useEffect, useState, useSyncExternalStore } from "react";

import { usePrefs } from "../../app/prefsContext.ts";
import { APP_CONFIG } from "../../config.ts";
import { createLogger } from "../../lib/logger.ts";
import type { AlertSwitch } from "./alertOutputContext.ts";
import { notifyEnabled, notifyPermission, requestNotifyPermission, showNotification } from "./browserAlerts.ts";
import type { NotifyPermission } from "./browserAlerts.ts";
import { createSoundChannel } from "./soundChannel.ts";
import type { SoundChannel } from "./soundChannel.ts";

const log = createLogger("alerts.switches");

const MESSAGES = {
  soundUnsupported: "这个浏览器不支持网页提示音，开关保持关闭。",
  notifyUnsupported: "这个浏览器不支持网页通知（或页面不在安全连接下），开关保持关闭。",
  notifyDenied: "浏览器没有授予通知权限，开关已关闭。需要时请先在浏览器的网站设置里允许本站发通知，再回来打开。",
  notifyDismissed: "没有拿到通知权限（授权弹窗被关掉了），开关已关闭。需要时再点一次。",
  notifyFailed: "这个浏览器弹不出通知（多数手机浏览器不支持），开关已关闭。",
} as const;

const SOUND_BLOCKED = { locked: "点一下页面后才能出声", unsupported: "这个浏览器不支持网页提示音" } as const;

const SAMPLE = { title: "通知已开启", body: "有新提醒时会像这样弹出来。", tag: "alerts:sample" } as const;

/** 能解锁音频的手势。触屏上 pointerdown 不算激活，要等抬手（pointerup）。 */
const GESTURES = ["pointerdown", "pointerup", "keydown"] as const;

export type SetMessage = (message: string | null) => void;

function deniedMessage(permission: NotifyPermission): string {
  if (permission === "unsupported") return MESSAGES.notifyUnsupported;
  return permission === "denied" ? MESSAGES.notifyDenied : MESSAGES.notifyDismissed;
}

/** 用户已经在这个页面里点过（例如刚点了登录）：浏览器通常允许直接出声。 */
function alreadyActivated(): boolean {
  return "userActivation" in navigator && navigator.userActivation.hasBeenActive;
}

/** 该响却还出不了声时，盯着用户的下一次点击 / 按键去解锁；能响之后就不再听。 */
function useUnlockOnGesture(channel: SoundChannel, waiting: boolean): void {
  useEffect(() => {
    if (!waiting) return undefined;
    const unlock = (): void => {
      channel.unlock(false);
    };
    if (alreadyActivated()) unlock();
    for (const gesture of GESTURES) window.addEventListener(gesture, unlock);
    return () => {
      for (const gesture of GESTURES) window.removeEventListener(gesture, unlock);
    };
  }, [channel, waiting]);
}

/**
 * 开关开着就参与「几个标签页里谁来响」的排队。浏览器冻结后台标签页后它占着位子也响不了，
 * 别的标签页跟着哑：冻结前先让位，解冻后重新排队。
 */
function useSoundQueue(channel: SoundChannel, on: boolean): void {
  useEffect(() => {
    const join = (): void => {
      channel.setOn(on);
    };
    const leave = (): void => {
      log.info("sound.frozen", { on });
      channel.setOn(false);
    };
    join();
    document.addEventListener("freeze", leave);
    document.addEventListener("resume", join);
    return () => {
      document.removeEventListener("freeze", leave);
      document.removeEventListener("resume", join);
    };
  }, [channel, on]);
}

export interface SoundSwitch extends AlertSwitch {
  readonly blocked: string | null;
  readonly play: () => boolean;
}

/** 提示音开关。打开发生在点击手势里：创建 / 恢复音频上下文并试听一声。 */
export function useSoundSwitch(setMessage: SetMessage): SoundSwitch {
  const { prefs, setSentinelAlert } = usePrefs();
  const [channel] = useState(() => createSoundChannel(APP_CONFIG.alerts.beep, APP_CONFIG.alerts.soundLock));
  const state = useSyncExternalStore(channel.state.subscribe, channel.state.getState);
  const on = prefs.sentinelSound;
  useSoundQueue(channel, on);
  useEffect(
    () => () => {
      channel.close();
    },
    [channel],
  );
  useUnlockOnGesture(channel, on && state === "locked");
  const toggle = (): void => {
    if (on) {
      setSentinelAlert("sentinelSound", false);
      return;
    }
    const supported = channel.unlock(true);
    log.info("sound.toggle", { on: supported });
    setMessage(supported ? null : MESSAGES.soundUnsupported);
    if (supported) setSentinelAlert("sentinelSound", true);
  };
  return { on, toggle, blocked: on && state !== "ready" ? SOUND_BLOCKED[state] : null, play: channel.play };
}

export interface NotifySwitch extends AlertSwitch {
  /** 真要弹时一条也没弹出来：关掉开关并说明，不装作还开着。 */
  readonly fail: () => void;
}

/**
 * 浏览器通知开关。权限只在用户点开关时才向浏览器请求；拿到权限后弹一条样例，
 * 没拿到、或样例弹不出来时开关回落并说明原因。偏好里开着但权限已被收回时，按「关」显示。
 */
export function useNotifySwitch(setMessage: SetMessage): NotifySwitch {
  const { prefs, setSentinelAlert } = usePrefs();
  const on = notifyEnabled(prefs);
  const settle = (enabled: boolean, message: string | null): void => {
    setSentinelAlert("sentinelNotify", enabled);
    setMessage(message);
  };
  const enable = async (): Promise<void> => {
    const before = notifyPermission();
    // 只有还没问过（default）才请浏览器弹窗；已经拒绝过的不会再弹，直接说明怎么改。
    const result = before === "default" ? await requestNotifyPermission() : before;
    const sampled = result === "granted" && showNotification(SAMPLE);
    log.info("notify.toggle", { before, result, sampled });
    if (result === "granted") settle(sampled, sampled ? null : MESSAGES.notifyFailed);
    else settle(false, deniedMessage(result));
  };
  const toggle = (): void => {
    if (on) setSentinelAlert("sentinelNotify", false);
    else void enable();
  };
  const fail = (): void => {
    const permission = notifyPermission();
    log.warn("notify.auto_off", { permission });
    settle(false, permission === "granted" ? MESSAGES.notifyFailed : deniedMessage(permission));
  };
  return { on, toggle, fail };
}
