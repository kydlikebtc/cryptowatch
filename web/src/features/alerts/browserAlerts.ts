import { createLogger } from "../../lib/logger.ts";
import type { Prefs, SentinelAlertKey } from "../../lib/prefs.ts";
import { createStore } from "../../lib/store.ts";
import type { ReadableStore } from "../../lib/store.ts";

/**
 * 提醒碰浏览器的那一层：系统通知与提示音。
 * 每次调用时才去看 window 上有没有对应的接口（不支持的浏览器、非安全上下文里都没有），
 * 所有调用都兜住异常——提醒出问题不能影响页面本身。
 */

const log = createLogger("alerts.browser");

/** 一条系统通知。tag 相同的后一条会顶掉前一条：几个标签页各弹一次也只留一条。 */
export interface AlertNote {
  readonly title: string;
  readonly body: string;
  readonly tag: string;
}

export type NotifyPermission = NotificationPermission | "unsupported";

function notificationApi(): typeof Notification | null {
  return "Notification" in window ? window.Notification : null;
}

/** 当前的通知权限；浏览器不支持（或不是安全上下文）时为 unsupported。只读，不会弹窗。 */
export function notifyPermission(): NotifyPermission {
  return notificationApi()?.permission ?? "unsupported";
}

/**
 * 请浏览器弹出授权窗口。只能在用户点击开关时调用；结果由用户在浏览器自己的弹窗里决定。
 * 用户直接关掉弹窗时结果是 default，调用方按「没有授权」处理。
 */
export async function requestNotifyPermission(): Promise<NotifyPermission> {
  const api = notificationApi();
  if (api === null) return "unsupported";
  try {
    const result = await api.requestPermission();
    log.info("notify.permission_result", { result });
    return result;
  } catch (error) {
    log.warn("notify.permission_failed", { error });
    return api.permission;
  }
}

/** 弹一条系统通知；没有权限、浏览器不支持或构造失败（多数手机浏览器会抛错）时返回 false。 */
export function showNotification(note: AlertNote): boolean {
  const api = notificationApi();
  if (api?.permission !== "granted") return false;
  try {
    const notification = new api(note.title, { body: note.body, tag: note.tag });
    notification.onclick = () => {
      window.focus();
      notification.close();
    };
    return true;
  } catch (error) {
    log.warn("notify.show_failed", { error, tag: note.tag });
    return false;
  }
}

/** 通知开关真正生效：偏好开着，而且浏览器此刻还给着权限（用户随时可以在浏览器里收回）。 */
export function notifyEnabled(prefs: Pick<Prefs, "sentinelNotify">): boolean {
  return prefs.sentinelNotify && notifyPermission() === "granted";
}

/** 有没有开着的提醒：决定不在终端页、或页面在后台时还要不要继续取哨兵数据。 */
export function alertsEnabled(prefs: Pick<Prefs, SentinelAlertKey>): boolean {
  return prefs.sentinelSound || notifyEnabled(prefs);
}

export interface BeepConfig {
  /** 依次响的几个音（Hz）。 */
  readonly freqsHz: readonly number[];
  /** 每个音的时长与间隔（秒）。 */
  readonly toneS: number;
  readonly gapS: number;
  /** 音量（0–1）。 */
  readonly gain: number;
}

/** locked = 浏览器还不许出声（用户没点过页面，或被系统打断）；ready = 现在就能响。 */
export type SoundState = "locked" | "ready" | "unsupported";

export interface Beeper {
  readonly state: ReadableStore<SoundState>;
  /**
   * 在用户手势（点击 / 按键）里调用：创建并恢复音频上下文——浏览器不允许页面自己开始出声。
   * sample 为 true 时顺便响一声，让用户知道提示音是什么样。返回浏览器是否支持。
   */
  readonly unlock: (sample: boolean) => boolean;
  /** 新事件到达时调用：音频上下文在运行才响，返回是否真的响了。 */
  readonly play: () => boolean;
  readonly close: () => void;
}

/** 用振荡器合成几个短音；每个振荡器只能启动一次，所以每次都新建。 */
function schedule(ctx: AudioContext, config: BeepConfig): void {
  const gain = ctx.createGain();
  gain.gain.value = config.gain;
  gain.connect(ctx.destination);
  config.freqsHz.forEach((freq, index) => {
    const start = ctx.currentTime + index * (config.toneS + config.gapS);
    const osc = ctx.createOscillator();
    osc.type = "sine";
    osc.frequency.setValueAtTime(freq, start);
    osc.connect(gain);
    osc.start(start);
    osc.stop(start + config.toneS);
    if (index === config.freqsHz.length - 1) {
      osc.onended = () => {
        gain.disconnect();
      };
    }
  });
}

function audioSupported(): boolean {
  return "AudioContext" in window;
}

function openContext(): AudioContext | null {
  if (!audioSupported()) return null;
  try {
    return new window.AudioContext();
  } catch (error) {
    log.warn("beep.context_failed", { error });
    return null;
  }
}

/** 没在运行就请求恢复；除了 suspended，iOS 来电、切应用后还会停在 interrupted。 */
function resume(ctx: AudioContext): void {
  if (ctx.state === "running" || ctx.state === "closed") return;
  ctx.resume().catch((error: unknown) => {
    log.warn("beep.resume_failed", { error });
  });
}

function run(ctx: AudioContext, config: BeepConfig): boolean {
  try {
    schedule(ctx, config);
    return true;
  } catch (error) {
    log.warn("beep.play_failed", { error });
    return false;
  }
}

interface AudioHandle {
  readonly state: ReadableStore<SoundState>;
  /** 第一次调用时才创建音频上下文；创建不出来返回 null。 */
  readonly ensure: () => AudioContext | null;
  readonly close: () => void;
}

/** 按需创建的音频上下文，外加一个跟着它走的「现在能不能出声」。 */
function createAudioHandle(): AudioHandle {
  const state = createStore<SoundState>(audioSupported() ? "locked" : "unsupported");
  let ctx: AudioContext | null = null;
  const track = (target: AudioContext): void => {
    const next = target.state === "running" ? "ready" : "locked";
    if (state.getState() !== next) log.debug("beep.state", { audio: target.state, next });
    state.setState(() => next);
  };
  return {
    state,
    ensure: () => {
      if (ctx !== null) return ctx;
      const target = openContext();
      ctx = target;
      if (target === null) {
        state.setState(() => "unsupported");
        return null;
      }
      target.onstatechange = () => {
        if (target === ctx) track(target);
      };
      track(target);
      return target;
    },
    close: () => {
      const target = ctx;
      ctx = null;
      if (target === null) return;
      state.setState(() => "locked");
      target.close().catch((error: unknown) => {
        log.warn("beep.close_failed", { error });
      });
    },
  };
}

/** 提示音。音频上下文到第一次 unlock 才创建。 */
export function createBeeper(config: BeepConfig): Beeper {
  const { state, ensure, close } = createAudioHandle();
  return {
    state,
    unlock: (sample) => {
      const target = ensure();
      if (target === null) return false;
      resume(target);
      // 手势里排进去的音，上下文一恢复就会响；不必等 resume 完成。
      if (sample) run(target, config);
      return true;
    },
    play: () => {
      const target = ensure();
      if (target === null) return false;
      if (target.state !== "running") {
        // 还没被用户手势解锁：这一声放弃（等恢复后再补响只会让人摸不着头脑），顺手再请求恢复一次。
        log.debug("beep.blocked", { state: target.state });
        resume(target);
        return false;
      }
      return run(target, config);
    },
    close,
  };
}
