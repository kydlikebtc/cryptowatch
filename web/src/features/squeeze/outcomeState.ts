import type { Outcome, OutcomeWindow, SignalRow } from "../../contract/index.ts";

const MINUTE_MS = 60_000;
const HOUR_MS = 60 * MINUTE_MS;

/** 归因窗口的四种状态；后三种在数据里都是 null，必须分开说。 */
export type OutcomeState =
  | { readonly kind: "filled"; readonly outcome: Outcome }
  /** 窗口还没走完；dueMs 之后才会回填。 */
  | { readonly kind: "not_due"; readonly dueMs: number }
  /** 到期了，还在等完整的 K 线。 */
  | { readonly kind: "pending" }
  /** 服务已放弃，不会再有结果。 */
  | { readonly kind: "given_up" };

/** 窗口名里的小时数："24h" → 24。 */
export function windowHours(window: OutcomeWindow): number {
  return Number.parseInt(window, 10);
}

/** 到期的算法与服务端一致：触发时刻 + 窗口 + 收盘后的等待时间。nowMs 在回放时是那个时刻。 */
export function outcomeState(
  signal: SignalRow,
  window: OutcomeWindow,
  nowMs: number,
  settleDelayMin: number,
): OutcomeState {
  const outcome = signal.outcomes[window];
  if (outcome !== null) return { kind: "filled", outcome };
  const hours = windowHours(window);
  if (signal.given_up_h.includes(hours)) return { kind: "given_up" };
  const dueMs = signal.triggered_ms + hours * HOUR_MS + settleDelayMin * MINUTE_MS;
  return nowMs < dueMs ? { kind: "not_due", dueMs } : { kind: "pending" };
}
