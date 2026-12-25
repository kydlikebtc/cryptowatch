import { onTestFinished, vi } from "vitest";

/** 假的 service worker 登记处（jsdom 没有）。用例结束自动卸掉。 */
export interface FakeWorkerNote {
  readonly title: string;
  readonly body: string | undefined;
  readonly tag: string | undefined;
}

type Register = (url: string, options?: RegistrationOptions) => Promise<unknown>;

export interface FakeWorkerApi {
  readonly register: ReturnType<typeof vi.fn<Register>>;
  /** 由 worker 弹出的通知，按先后顺序。 */
  readonly shown: FakeWorkerNote[];
  /** 正在安装的 worker 装好了。 */
  readonly activate: () => void;
}

export interface FakeWorkerOptions {
  /** 注册直接失败（例如 Firefox 的隐私窗口）。 */
  readonly refuseRegister?: boolean;
  /** 弹通知时失败（例如权限刚被收回）。 */
  readonly refuseShow?: boolean;
  /** 注册时还没装好，要等 activate()。 */
  readonly installing?: boolean;
}

export function stubServiceWorker(options: FakeWorkerOptions = {}): FakeWorkerApi {
  const shown: FakeWorkerNote[] = [];
  const registration = {
    showNotification: vi.fn((title: string, init: NotificationOptions = {}) => {
      if (options.refuseShow === true) return Promise.reject(new TypeError("No notification permission"));
      shown.push({ title, body: init.body, tag: init.tag });
      return Promise.resolve();
    }),
  };
  let activate: () => void = () => undefined;
  const ready = new Promise<typeof registration>((resolve) => {
    activate = () => {
      resolve(registration);
    };
  });
  const register = vi.fn<Register>(() => {
    if (options.refuseRegister === true) return Promise.reject(new DOMException("denied", "SecurityError"));
    if (options.installing !== true) activate();
    return Promise.resolve(registration);
  });
  Object.defineProperty(navigator, "serviceWorker", { configurable: true, value: { register, ready } });
  onTestFinished(() => {
    Reflect.deleteProperty(navigator, "serviceWorker");
  });
  return { register, shown, activate };
}
