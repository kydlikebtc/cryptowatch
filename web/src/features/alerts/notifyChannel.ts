import { createLogger } from "../../lib/logger.ts";
import { notifyPermission, showNotification } from "./browserAlerts.ts";
import type { AlertNote } from "./browserAlerts.ts";

/**
 * 系统通知由谁来弹：手机浏览器（Android 的 Chrome、装到主屏幕的 iOS 网页）只许 service worker 弹，
 * 所以有它就交给它；没有、注册不上或弹不出来时，退回页面自己弹。
 * 只在真的要弹通知时才注册：没开过通知的人，浏览器里不会多出任何东西。
 */

const log = createLogger("alerts.notify");

export const NOTIFY_WORKER = {
  /** 放在根目录，作用范围才盖得住每个页面。脚本本身见 public/sw.js：只管通知，不碰请求与缓存。 */
  url: "/sw.js",
  /** 检查更新时不用浏览器缓存里的旧脚本。 */
  options: { updateViaCache: "none" },
  /** 装这么久还没好就不等了，改由页面自己弹。 */
  readyTimeoutMs: 5_000,
} as const satisfies { url: string; options: RegistrationOptions; readyTimeoutMs: number };

export interface NotifyChannel {
  /** 提前把 worker 装好。不支持或装不上时什么也不发生。 */
  readonly prepare: () => Promise<void>;
  /**
   * 弹一条。返回 false = 当场就知道弹不出来；返回 true 之后才发现弹不出来的，再调 onFailed。
   * 交给 worker 弹是异步的，浏览器不会当场告诉结果。
   */
  readonly show: (note: AlertNote, onFailed: () => void) => boolean;
}

type Registration = Pick<ServiceWorkerRegistration, "showNotification">;

function workers(): ServiceWorkerContainer | null {
  return "serviceWorker" in navigator ? navigator.serviceWorker : null;
}

/** 注册并等它能用；装不上或等太久返回 null。 */
async function connect(container: ServiceWorkerContainer): Promise<Registration | null> {
  let timer: ReturnType<typeof setTimeout> | undefined;
  const timeout = new Promise<null>((resolve) => {
    timer = setTimeout(() => {
      log.warn("notify.worker_timeout", { ms: NOTIFY_WORKER.readyTimeoutMs });
      resolve(null);
    }, NOTIFY_WORKER.readyTimeoutMs);
  });
  try {
    // 刚注册时它还在安装，这时弹会报错；ready 等到装好为止。
    const ready = container.register(NOTIFY_WORKER.url, NOTIFY_WORKER.options).then(() => container.ready);
    return await Promise.race([ready, timeout]);
  } catch (error) {
    log.warn("notify.worker_failed", { error });
    return null;
  } finally {
    clearTimeout(timer);
  }
}

async function showByWorker(registration: Registration, note: AlertNote): Promise<boolean> {
  try {
    await registration.showNotification(note.title, { body: note.body, tag: note.tag });
    return true;
  } catch (error) {
    log.warn("notify.worker_show_failed", { error, tag: note.tag });
    return false;
  }
}

export function createNotifyChannel(): NotifyChannel {
  let connecting: Promise<Registration | null> | null = null;
  const connected = async (container: ServiceWorkerContainer): Promise<Registration | null> => {
    connecting ??= connect(container);
    const registration = await connecting;
    // 这次没成不代表以后都不成（例如刚好断网），留到下次再试。
    if (registration === null) connecting = null;
    return registration;
  };
  return {
    prepare: async () => {
      const container = workers();
      if (container !== null) await connected(container);
    },
    show: (note, onFailed) => {
      if (notifyPermission() !== "granted") return false;
      const container = workers();
      if (container === null) return showNotification(note);
      const deliver = async (): Promise<void> => {
        const registration = await connected(container);
        const shown = registration !== null && (await showByWorker(registration, note));
        if (!shown && !showNotification(note)) onFailed();
      };
      void deliver();
      return true;
    },
  };
}
