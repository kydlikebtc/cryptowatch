import { expect, test } from "@playwright/test";
import type { Page } from "@playwright/test";

/**
 * 提醒类用例共用（不是用例文件）：系统通知换成只记账的替身（真实的授权弹窗自动化点不到），
 * 页面自己弹的与交给 service worker 弹的记在一起；worker 本身是真的注册、真的安装。
 * 音频上下文与标签页锁用浏览器自己的，只数响了几个音。
 */

/** 一声提示 = 两个音。 */
export const TONES_PER_BEEP = 2;

interface Recorder {
  /** 弹过的通知标题。 */
  readonly shown: readonly string[];
  /** 排进音频上下文的音的个数。 */
  readonly tones: number;
}

/** 在页面自己的脚本之前运行（写成文本：用例这一侧没有浏览器的类型）。 */
export const RECORD_SCRIPT = `
window.__alerts = { shown: [], tones: 0 };
window.Notification = class {
  static permission = "granted";
  static requestPermission() { return Promise.resolve("granted"); }
  constructor(title) { window.__alerts.shown.push(title); }
  close() {}
};
if (window.ServiceWorkerRegistration) {
  ServiceWorkerRegistration.prototype.showNotification = function (title) {
    window.__alerts.shown.push(title);
    return Promise.resolve();
  };
}
const createOscillator = AudioContext.prototype.createOscillator;
AudioContext.prototype.createOscillator = function () {
  window.__alerts.tones += 1;
  return createOscillator.call(this);
};
`;

/**
 * 「断网」只拦新请求，掐不断已经连着的推送。这里记下页面开的推送连接，断网时由用例当成断线报给页面；
 * 之后的重连、失败与恢复都是真实的。
 */
export const TRACK_STREAMS_SCRIPT = `
window.__streams = [];
const NativeEventSource = window.EventSource;
window.EventSource = class extends NativeEventSource {
  constructor(url) { super(url); window.__streams.push(this); }
};
`;
export const DROP_STREAMS = `window.__streams.splice(0).forEach((stream) => { stream.close(); stream.onerror(new Event("error")); })`;

/** 真的开一个音频上下文，看它能不能走起来；几秒内没动静就是放不出声音。 */
const PROBE_AUDIO = `(async () => {
  if (!("AudioContext" in window)) return false;
  const context = new AudioContext();
  const waited = new Promise((done) => setTimeout(done, 3000));
  await Promise.race([context.resume().catch(() => undefined), waited]);
  const running = context.state === "running";
  await context.close().catch(() => undefined);
  return running;
})()`;

/**
 * 这个浏览器在这台机器上能不能出声；没有声卡的自动检查机器上，有的浏览器音频上下文一直停着。会停在登录页。
 * 每次都跑的 chromium 没有声卡也出得了声：放不出就是真的坏了，直接算失败，不许把声音用例悄悄跳过。
 */
export async function canPlaySound(page: Page): Promise<boolean> {
  await page.goto("/login");
  await page.getByLabel("订阅码").click();
  const audible = await page.evaluate<boolean>(PROBE_AUDIO);
  if (test.info().project.name === "chromium") expect(audible, "chromium 应当随时能出声").toBe(true);
  return audible;
}

/** 专测声音的用例先调它（登录之前，跳过时不留下没退出的会话）。只看环境：环境能出声而页面没响，仍然算失败。 */
export async function requireSound(page: Page): Promise<void> {
  test.skip(!(await canPlaySound(page)), "这台机器上的浏览器放不出声音，响几声无从核对");
}

const recorded = (page: Page): Promise<Recorder> => page.evaluate<Recorder>("window.__alerts");

export async function titles(page: Page): Promise<readonly string[]> {
  return (await recorded(page)).shown;
}

export async function tones(page: Page): Promise<number> {
  return (await recorded(page)).tones;
}
