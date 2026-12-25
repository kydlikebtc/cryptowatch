import { useEffect, useRef, useState, useSyncExternalStore } from "react";

import { usePrefs } from "../../app/prefsContext.ts";
import { APP_CONFIG } from "../../config.ts";
import { createLogger } from "../../lib/logger.ts";
import type { AlertSwitch } from "./alertOutputContext.ts";
import { notifyEnabled, notifyPermission, requestNotifyPermission } from "./browserAlerts.ts";
import type { AlertNote, NotifyPermission } from "./browserAlerts.ts";
import { createNotifyChannel } from "./notifyChannel.ts";
import { createSoundChannel } from "./soundChannel.ts";
import type { SoundChannel } from "./soundChannel.ts";

const log = createLogger("alerts.switches");

/** 给用户的说明：全文放在开关旁边，短句放在顶栏。终端页两处同时出现，文字不能一样。 */
export interface AlertMessage {
  readonly brief: string;
  readonly full: string;
}

const NO_PERMISSION = "通知已关：没有权限";

const MESSAGES = {
  soundUnsupported: {
    brief: "提示音开不了：浏览器不支持",
    full: "这个浏览器不支持网页提示音，开关保持关闭。",
  },
  notifyUnsupported: {
    brief: "通知开不了：浏览器不支持",
    full: "这个浏览器不支持网页通知（或页面不在安全连接下），开关保持关闭。",
  },
  notifyNeedsInstall: {
    brief: "通知开不了：先添加到主屏幕",
    full: "这台设备只允许主屏幕上的网页发通知：请先用浏览器的「分享 → 添加到主屏幕」，再从主屏幕打开本站（要重新登录一次），开关保持关闭。",
  },
  notifyDenied: {
    brief: NO_PERMISSION,
    full: "浏览器没有授予通知权限，开关已关闭。需要时请先在浏览器的网站设置里允许本站发通知，再回来打开。",
  },
  notifyDismissed: {
    brief: NO_PERMISSION,
    full: "没有拿到通知权限（授权弹窗被关掉了），开关已关闭。需要时再点一次。",
  },
  notifyLapsed: {
    brief: NO_PERMISSION,
    full: "浏览器没有授予通知权限，开关已关闭。需要时再打开一次，浏览器会询问。",
  },
  notifyFailed: {
    brief: "通知已关：弹不出来",
    full: "这个浏览器弹不出通知（部分手机浏览器不支持），开关已关闭。",
  },
} as const satisfies Readonly<Record<string, AlertMessage>>;

const SOUND_BLOCKED = { locked: "点一下页面后才能出声", unsupported: "这个浏览器不支持网页提示音" } as const;

const SAMPLE = { title: "通知已开启", body: "有新提醒时会像这样弹出来。", tag: "alerts:sample" } as const;

/** 能解锁音频的手势。触屏上 pointerdown 不算激活，要等抬手；抬手算不算各家浏览器不一，再听 click 兜底。 */
const GESTURES = ["pointerdown", "pointerup", "click", "keydown"] as const;

export type SetMessage = (message: AlertMessage | null) => void;

/** iOS 只给主屏幕上的网页通知接口；`standalone` 是它独有的属性，false = 还在浏览器里打开。 */
function installable(): boolean {
  return "standalone" in navigator && navigator.standalone === false;
}

/** 没有权限时的说明。default 有两种来历：刚才的授权弹窗被关掉了，或者根本没弹过（打开页面时、用中途）。 */
function deniedMessage(permission: NotifyPermission, asked: boolean): AlertMessage {
  if (permission === "unsupported") return installable() ? MESSAGES.notifyNeedsInstall : MESSAGES.notifyUnsupported;
  if (permission === "denied") return MESSAGES.notifyDenied;
  return asked ? MESSAGES.notifyDismissed : MESSAGES.notifyLapsed;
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
  /** 偏好里开着；真正能不能弹还要看浏览器此刻给不给权限。 */
  readonly wanted: boolean;
  /** 弹一条，见 NotifyChannel.show。 */
  readonly show: (note: AlertNote, onFailed: () => void) => boolean;
  /** 真要弹时一条也没弹出来：关掉开关并说明，不装作还开着。 */
  readonly fail: () => void;
}

/**
 * 偏好开着、浏览器却没给权限（被收回了，或本来就没给）：把偏好也写成关并说明，只显示成「关」不够——
 * 之后在某个标签页重新授权时存储里的值没有变化，浏览器不会告诉别的标签页，它们就一直当作没授权。
 * 是别的标签页先发现、先关掉的，这里也说明；那边重新打开了，这里的说明就收掉。
 * 有三种情形不动偏好：
 * - 开关刚在别的标签页打开：那边是拿到授权才打开的，这里的权限可能晚一步才跟上，关回去就关错了；
 * - 历史回放中：开关本来就按关闭处理，等回到实时再看；
 * - 浏览器根本没有通知接口：谈不上重新授权，留到真要弹时由 fail 说明。
 */
function useLapsedNotify(setMessage: SetMessage): void {
  const { prefs, setSentinelAlert, alertsLocked } = usePrefs();
  const wanted = prefs.sentinelNotify;
  const locked = alertsLocked !== null;
  const permission = notifyPermission();
  /** 上一次看到的偏好；null 表示刚打开页面，还没看过。 */
  const seen = useRef<boolean | null>(null);
  useEffect(() => {
    if (locked) return;
    const before = seen.current;
    seen.current = wanted;
    if (permission === "granted") {
      if (wanted) setMessage(null);
      return;
    }
    const lapsed = before === true || (before === null && wanted);
    if (permission === "unsupported" || !lapsed) return;
    log.warn("notify.no_permission", { permission, wanted });
    if (wanted) setSentinelAlert("sentinelNotify", false);
    setMessage(deniedMessage(permission, false));
  }, [locked, permission, setMessage, setSentinelAlert, wanted]);
}

/**
 * 浏览器通知开关。权限只在用户点开关时才向浏览器请求；拿到权限后弹一条样例，
 * 没拿到、或样例弹不出来时开关回落并说明原因。偏好里开着但权限已被收回时，按「关」显示并把偏好也改成关。
 */
export function useNotifySwitch(setMessage: SetMessage): NotifySwitch {
  const { prefs, setSentinelAlert } = usePrefs();
  const [channel] = useState(createNotifyChannel);
  const on = notifyEnabled(prefs);
  useLapsedNotify(setMessage);
  // 开着就先把 worker 装好（顺便检查有没有新版本）：等到真要弹时再装，第一条会晚一拍。
  useEffect(() => {
    if (on) void channel.prepare();
  }, [channel, on]);
  const settle = (enabled: boolean, message: AlertMessage | null): void => {
    setSentinelAlert("sentinelNotify", enabled);
    setMessage(message);
  };
  const fail = (): void => {
    const permission = notifyPermission();
    log.warn("notify.auto_off", { permission });
    settle(false, permission === "granted" ? MESSAGES.notifyFailed : deniedMessage(permission, false));
  };
  const enable = async (): Promise<void> => {
    const before = notifyPermission();
    // 只有还没问过（default）才请浏览器弹窗；已经拒绝过的不会再弹，直接说明怎么改。
    const result = before === "default" ? await requestNotifyPermission() : before;
    const sampled = result === "granted" && channel.show(SAMPLE, fail);
    log.info("notify.toggle", { before, result, sampled });
    if (result === "granted") settle(sampled, sampled ? null : MESSAGES.notifyFailed);
    else settle(false, deniedMessage(result, true));
  };
  const toggle = (): void => {
    if (on) setSentinelAlert("sentinelNotify", false);
    else void enable();
  };
  return { on, wanted: prefs.sentinelNotify, toggle, show: channel.show, fail };
}
