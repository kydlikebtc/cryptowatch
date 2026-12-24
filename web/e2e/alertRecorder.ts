import type { Page } from "@playwright/test";

/**
 * 提醒类用例共用（不是用例文件）：系统通知换成只记账的替身（真实的授权弹窗自动化点不到）；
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
const createOscillator = AudioContext.prototype.createOscillator;
AudioContext.prototype.createOscillator = function () {
  window.__alerts.tones += 1;
  return createOscillator.call(this);
};
`;

const recorded = (page: Page): Promise<Recorder> => page.evaluate<Recorder>("window.__alerts");

export async function titles(page: Page): Promise<readonly string[]> {
  return (await recorded(page)).shown;
}

export async function tones(page: Page): Promise<number> {
  return (await recorded(page)).tones;
}
