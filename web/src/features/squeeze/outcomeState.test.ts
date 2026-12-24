import { describe, expect, it } from "vitest";

import type { Outcome, SignalRow } from "../../contract/index.ts";
import { squeezeFixture } from "../../test/fixtures.ts";
import { outcomeState } from "./outcomeState.ts";

const MIN = 60_000;
const HOUR = 60 * MIN;
const T0 = 1_797_600_000_000;
const DELAY_MIN = 15;
const FILLED: Outcome = {
  ret_pct: 1.5,
  mfe_pct: 3,
  mae_pct: -1,
  filled_ms: T0 + 5 * HOUR,
  btc_ret_pct: null,
  peers_ret_pct: null,
};

function signal(patch: Partial<SignalRow> = {}): SignalRow {
  const outcomes = { "4h": null, "24h": null, "48h": null, "72h": null };
  return { ...squeezeFixture().payload.signals[0]!, triggered_ms: T0, given_up_h: [], outcomes, ...patch };
}

describe("归因窗口的状态", () => {
  it("已有结果的直接给结果", () => {
    const row = signal({ outcomes: { "4h": FILLED, "24h": null, "48h": null, "72h": null } });
    expect(outcomeState(row, "4h", T0 + 6 * HOUR, DELAY_MIN)).toEqual({ kind: "filled", outcome: FILLED });
  });

  it("窗口还没走完（含收盘后的等待时间）：未到期，并给出到期时刻", () => {
    const dueMs = T0 + 24 * HOUR + DELAY_MIN * MIN;
    expect(outcomeState(signal(), "24h", T0 + HOUR, DELAY_MIN)).toEqual({ kind: "not_due", dueMs });
    expect(outcomeState(signal(), "24h", dueMs - 1, DELAY_MIN)).toEqual({ kind: "not_due", dueMs });
  });

  it("到期了还没有结果：待回填", () => {
    const dueMs = T0 + 24 * HOUR + DELAY_MIN * MIN;
    expect(outcomeState(signal(), "24h", dueMs, DELAY_MIN)).toEqual({ kind: "pending" });
  });

  it("服务已放弃的窗口：无法回填；只影响点名的那个窗口", () => {
    const row = signal({ given_up_h: [48] });
    const late = T0 + 500 * HOUR;
    expect(outcomeState(row, "48h", late, DELAY_MIN)).toEqual({ kind: "given_up" });
    expect(outcomeState(row, "72h", late, DELAY_MIN)).toEqual({ kind: "pending" });
  });
});
