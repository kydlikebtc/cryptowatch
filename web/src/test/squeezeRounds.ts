import type { SignalRow, SqueezeBlock, SqueezeCandidate, SqueezeEnvelope } from "../contract/index.ts";
import { blockFixture } from "./fixtures.ts";
import type { FakeServices } from "./render.tsx";

/** 按「第几轮扫描」造妖币快照：第 0 轮就是契约夹具，之后每轮晚 10 分钟。 */

const BASE = blockFixture("squeeze");
const FIRST_MS = BASE.payload.run.started_ms;
export const ROUND_MS = 600_000;

/** 阶段的中文名，取自契约夹具；名字由服务端规则下发，用例里不手抄。 */
export function stageName(code: string): string {
  const name = BASE.payload.rules.stages.find((stage) => stage.code === code)?.label;
  if (name === undefined) throw new Error(`夹具里没有这个阶段：${code}`);
  return name;
}

export const roundMs = (n: number): number => FIRST_MS + n * ROUND_MS;

/** 第 n 轮发现的一次「进入某阶段」。默认是 OKX 的 NOVA 从潜伏进入点火。 */
export function signalAt(n: number, patch: Partial<SignalRow> = {}): SignalRow {
  const base = BASE.payload.signals[0]!;
  const id = `sig-r${n}-${patch.sym ?? "NOVA"}`;
  return { ...base, id, exchange: "okx", sym: "NOVA", stage_code: "IGNITE", prev_stage_code: "STEALTH", triggered_ms: roundMs(n), ...patch };
}

/** 候选榜上的一个标的，第 n 轮进入当前阶段。 */
export function candidateAt(n: number, patch: Partial<SqueezeCandidate> = {}): SqueezeCandidate {
  return { ...BASE.payload.candidates[0]!, exchange: "okx", sym: "NOVA", stage_entered_ms: roundMs(n), ...patch };
}

export interface RoundRows {
  readonly signals?: readonly SignalRow[];
  readonly candidates?: readonly SqueezeCandidate[];
}

/** 第 n 轮的数据；多出来的信号与候选排在夹具原有的前面。 */
export function roundBlock(n: number, { signals = [], candidates = [] }: RoundRows = {}): SqueezeBlock {
  const base = BASE.payload;
  return {
    ...base,
    run: { ...base.run, id: `run-${n}`, started_ms: roundMs(n), finished_ms: roundMs(n) + 60_000 },
    signals: [...signals, ...base.signals],
    candidates: [...candidates, ...base.candidates],
  };
}

/** 服务端换成第 n 轮的数据；页面要等下一次拉取才看得到。时钟也跟着走到那一轮之后。 */
export function serverRound(services: FakeServices, n: number, rows: RoundRows = {}): void {
  const generatedMs = roundMs(n) + 90_000;
  const envelope: SqueezeEnvelope = { ...BASE, generated_ms: generatedMs, payload: roundBlock(n, rows) };
  const ids = [...(rows.signals ?? []), ...(rows.candidates ?? [])].map((row) => row.sym).join();
  services.replies.squeeze = { status: "ok", envelope, etag: `"round-${n}-${ids}"` };
  services.clock.nowMs = Math.max(services.clock.nowMs, generatedMs);
}
