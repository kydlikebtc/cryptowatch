import { fmtDateTime } from "../../../../src/lib/format.ts";

/** 滚动计数的时间窗，两个字段都由中继给出：窗口长度，以及实际从何时算起（不早于服务启动）。 */
export interface CountWindow {
  readonly window_min: number;
  readonly since_ms: number;
}

export function windowText({ window_min: minutes }: Pick<CountWindow, "window_min">): string {
  return `最近 ${minutes} 分钟`;
}

export function windowNote(counts: CountWindow): string {
  return `${windowText(counts)}，自 ${fmtDateTime(counts.since_ms)} 起（重启清零）`;
}
