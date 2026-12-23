import type { OiFlow } from "../../contract/index.ts";

export const OI_FLOW_KEYS = ["open_long", "close_short", "open_short", "close_long", "unknown"] as const;
export type OiFlowKey = (typeof OI_FLOW_KEYS)[number];

export const OI_FLOW_LABEL: Readonly<Record<OiFlowKey, string>> = {
  open_long: "开多",
  close_short: "平空",
  open_short: "开空",
  close_long: "平多",
  unknown: "不明",
};

export interface FlowSegment {
  readonly key: OiFlowKey;
  readonly value: number;
  /** 占比 0–100。 */
  readonly sharePct: number;
  /** 在 0–100 的横条上的起点。 */
  readonly x: number;
}

/** 把 OI 归因五项排成一条堆叠横条（偏多的两项在左，偏空的两项居中，不明在右）。合计为 0 返回空。 */
export function flowSegments(flow: OiFlow): readonly FlowSegment[] {
  const total = OI_FLOW_KEYS.reduce((sum, key) => sum + flow[key], 0);
  if (total <= 0) return [];
  let x = 0;
  return OI_FLOW_KEYS.map((key) => {
    const sharePct = (flow[key] / total) * 100;
    const segment = { key, value: flow[key], sharePct, x };
    x += sharePct;
    return segment;
  });
}
