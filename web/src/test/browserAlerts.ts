import { vi } from "vitest";

/**
 * 假的 Notification 与 AudioContext（jsdom 两者都没有）。
 * 用 vi.stubGlobal 装上去，测试结束由 vitest 的 unstubGlobals 自动卸掉。
 */

export interface ShownNotification {
  readonly title: string;
  readonly body: string | undefined;
  readonly tag: string | undefined;
  onclick: (() => void) | null;
  readonly close: () => void;
}

export interface FakeNotificationApi {
  /** 已经弹出的通知，按先后顺序。 */
  readonly shown: ShownNotification[];
  readonly requestPermission: ReturnType<typeof vi.fn<() => Promise<NotificationPermission>>>;
  /** 直接改当前权限（模拟用户在浏览器设置里改了）。 */
  readonly setPermission: (permission: NotificationPermission) => void;
}

export interface FakeNotificationOptions {
  readonly permission?: NotificationPermission;
  /** 用户在授权弹窗里的选择；不给则保持当前权限（相当于直接关掉弹窗）。 */
  readonly answer?: NotificationPermission;
  /** 构造通知时抛错（多数手机浏览器的行为）。 */
  readonly throwOnShow?: boolean;
}

export function stubNotification(options: FakeNotificationOptions = {}): FakeNotificationApi {
  const shown: ShownNotification[] = [];
  let permission: NotificationPermission = options.permission ?? "default";
  const requestPermission = vi.fn(() => {
    permission = options.answer ?? permission;
    return Promise.resolve(permission);
  });
  class FakeNotification implements ShownNotification {
    static get permission(): NotificationPermission {
      return permission;
    }
    static requestPermission = requestPermission;
    readonly title: string;
    readonly body: string | undefined;
    readonly tag: string | undefined;
    onclick: (() => void) | null = null;
    readonly close = vi.fn();
    constructor(title: string, init: NotificationOptions = {}) {
      if (options.throwOnShow === true) throw new TypeError("Illegal constructor");
      this.title = title;
      this.body = init.body;
      this.tag = init.tag;
      shown.push(this);
    }
  }
  vi.stubGlobal("Notification", FakeNotification);
  return {
    shown,
    requestPermission,
    setPermission: (next) => {
      permission = next;
    },
  };
}

export interface FakeOscillator {
  type: string;
  readonly frequency: { readonly setValueAtTime: ReturnType<typeof vi.fn> };
  readonly connect: ReturnType<typeof vi.fn>;
  readonly start: ReturnType<typeof vi.fn>;
  readonly stop: ReturnType<typeof vi.fn>;
  onended: (() => void) | null;
}

export interface FakeAudioApi {
  /** 创建过的音频上下文个数。 */
  readonly contexts: {
    state: AudioContextState;
    readonly moveTo: (state: AudioContextState) => void;
    readonly resume: ReturnType<typeof vi.fn>;
    readonly close: ReturnType<typeof vi.fn>;
  }[];
  /** 启动过的振荡器（每个音一个）。 */
  readonly oscillators: FakeOscillator[];
  readonly gains: {
    readonly gain: { value: number };
    readonly connect: ReturnType<typeof vi.fn>;
    readonly disconnect: ReturnType<typeof vi.fn>;
  }[];
}

export interface FakeAudioOptions {
  /** 新建的上下文处于什么状态；suspended 模拟浏览器的自动播放限制。 */
  readonly state?: AudioContextState;
  /** resume() 之后是否进入 running。 */
  readonly resumable?: boolean;
  readonly throwOnCreate?: boolean;
}

export function stubAudioContext(options: FakeAudioOptions = {}): FakeAudioApi {
  const api: FakeAudioApi = { contexts: [], oscillators: [], gains: [] };
  class FakeAudioContext {
    state: AudioContextState = options.state ?? "running";
    onstatechange: (() => void) | null = null;
    currentTime = 10;
    readonly destination = {};
    readonly resume = vi.fn(() => {
      if (options.resumable !== false) this.moveTo("running");
      return options.resumable === false ? Promise.reject(new Error("NotAllowedError")) : Promise.resolve();
    });
    readonly close = vi.fn(() => {
      this.moveTo("closed");
      return Promise.resolve();
    });
    /** 换状态并像浏览器那样通知（也用来模拟系统中途打断音频）。 */
    readonly moveTo = (state: AudioContextState): void => {
      this.state = state;
      this.onstatechange?.();
    };
    constructor() {
      if (options.throwOnCreate === true) throw new Error("NotSupportedError");
      api.contexts.push(this);
    }
    createGain() {
      const gain = { gain: { value: 1 }, connect: vi.fn(), disconnect: vi.fn() };
      api.gains.push(gain);
      return gain;
    }
    createOscillator() {
      const oscillator: FakeOscillator = {
        type: "",
        frequency: { setValueAtTime: vi.fn() },
        connect: vi.fn(),
        start: vi.fn(),
        stop: vi.fn(),
        onended: null,
      };
      api.oscillators.push(oscillator);
      return oscillator;
    }
  }
  vi.stubGlobal("AudioContext", FakeAudioContext);
  return api;
}
