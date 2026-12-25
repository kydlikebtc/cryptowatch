import { createContext, use } from "react";

import type { AlertNote } from "./browserAlerts.ts";

/**
 * 提醒的唯一出口。任何功能要提醒用户，都只做一件事：`useAlertOutput().emit({ sound, notifications })`。
 * 开关、浏览器权限、自动播放限制、几个标签页只响一声、回放时静音，都由这里处理。
 */

export interface AlertRequest {
  /** 要不要响一声；一次请求最多响一声，和通知条数无关。 */
  readonly sound: boolean;
  /** 要弹的系统通知；条数由调用方自己控制。tag 相同的会互相顶掉。 */
  readonly notifications: readonly AlertNote[];
}

export interface AlertResult {
  /** 本标签页真的响了。开关关着、浏览器不许出声、或该由别的标签页响时为 false。 */
  readonly played: boolean;
  /** 弹出了几条。交给 service worker 弹的先算弹出，过后发现没弹成会关掉开关并说明。 */
  readonly shown: number;
}

export interface AlertSwitch {
  readonly on: boolean;
  /** 只能在用户点击时调用：打开时要解锁音频 / 请浏览器授权，并给一次试听或样例。 */
  readonly toggle: () => void;
}

export interface AlertOutputApi {
  readonly sound: AlertSwitch;
  readonly notify: AlertSwitch;
  /** 开关没能打开、或被自动关掉时给用户的说明；没有为 null。 */
  readonly message: string | null;
  /** 同一条说明的短句，顶栏用；和 message 同时有、同时没有。 */
  readonly messageBrief: string | null;
  /** 用户看过了，收起说明。 */
  readonly clearMessage: () => void;
  /** 提示音开着却出不了声的原因（可直接展示）；能响或开关关着为 null。 */
  readonly soundBlocked: string | null;
  /** 发出一次提醒。引用始终不变，可以放心写进 effect 的依赖。 */
  readonly emit: (request: AlertRequest) => AlertResult;
}

export const AlertOutputContext = createContext<AlertOutputApi | null>(null);

export function useAlertOutput(): AlertOutputApi {
  const api = use(AlertOutputContext);
  if (!api) throw new Error("useAlertOutput 必须在 AlertOutputProvider 内使用");
  return api;
}
