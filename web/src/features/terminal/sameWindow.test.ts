import { describe, expect, it } from "vitest";

import { APP_CONFIG } from "../../config.ts";
import type { FlowWindow } from "../../contract/index.ts";
import { leanOf, windowVerdict } from "./sameWindow.ts";

const { evenShare } = APP_CONFIG.terminal.sameWindow;

function win(over: Partial<FlowWindow>): FlowWindow {
  const base = { hours: 1, end_ms: 1, spot_net_btc: 100, spot_vol_btc: 1_000, perp_net_btc: 500, perp_vol_btc: 10_000 };
  return { ...base, ...over };
}

const verdict = (spot: number | null, perp: number | null) =>
  windowVerdict(win({ spot_net_btc: spot, perp_net_btc: perp }), evenShare);

describe("leanOf", () => {
  it("净量占成交量不到门槛算「买卖差不多」，到了门槛才分方向", () => {
    expect(leanOf(9.9, 1_000, 0.01)).toBe("even");
    expect(leanOf(10, 1_000, 0.01)).toBe("buy");
    expect(leanOf(-10, 1_000, 0.01)).toBe("sell");
  });

  it("没有净量就没有方向，不当成 0", () => {
    expect(leanOf(null, null, 0.01)).toBeNull();
    expect(leanOf(null, 1_000, 0.01)).toBeNull();
  });

  it("有净量却没有成交量：判断不了，不说「差不多」", () => {
    expect(leanOf(500, null, 0.01)).toBeNull();
    expect(windowVerdict(win({ perp_vol_btc: null }), evenShare)).toBeNull();
  });

  it("这段时间完全没有成交：差不多", () => {
    expect(leanOf(0, 0, 0.01)).toBe("even");
  });
});

describe("windowVerdict", () => {
  it("同向与反向说得明明白白", () => {
    expect(verdict(100, 500)).toEqual({ text: "两边都在买", opposite: false });
    expect(verdict(-100, -500)).toEqual({ text: "两边都在卖", opposite: false });
    expect(verdict(100, -500)).toEqual({ text: "现货买、合约卖", opposite: true });
    expect(verdict(-100, 500)).toEqual({ text: "现货卖、合约买", opposite: true });
  });

  it("一边差不多时只说另一边，不算反向", () => {
    expect(verdict(100, 1)).toEqual({ text: "只有现货在买", opposite: false });
    expect(verdict(0, -500)).toEqual({ text: "只有合约在卖", opposite: false });
    expect(verdict(0, 0)).toEqual({ text: "两边买卖都差不多", opposite: false });
  });

  it("缺一边就不下结论", () => {
    expect(verdict(null, 500)).toBeNull();
    expect(verdict(100, null)).toBeNull();
  });
});
