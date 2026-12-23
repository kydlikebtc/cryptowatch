import { describe, expect, it } from "vitest";

import { MOVE_ACTIONS } from "../../contract/index.ts";
import { moveDir, moveText, venueDisabledReason, venueList } from "./text.ts";

describe("链上持仓层用词", () => {
  it("动作 × 方向的写法", () => {
    expect(MOVE_ACTIONS.map((action) => moveText(action, "long"))).toEqual(["开多", "加多", "减多", "平多", "反手做多"]);
    expect(moveText("close", "short")).toBe("平空");
  });

  it("买卖方向：加多与平空都是买入，加空与平多都是卖出", () => {
    expect(MOVE_ACTIONS.map((action) => moveDir(action, "long"))).toEqual([1, 1, -1, -1, 1]);
    expect(MOVE_ACTIONS.map((action) => moveDir(action, "short"))).toEqual([-1, -1, 1, 1, -1]);
  });

  it("场所停用原因按 venue_disabled:<场所> 取", () => {
    const items = [
      { id: "cex_account_level", title: "CEX 逐户持仓", reason: "没有逐户数据" },
      { id: "venue_disabled:okx", title: "OKX", reason: "该场所已在配置里停用" },
    ];
    expect(venueDisabledReason(items, "okx")).toBe("该场所已在配置里停用");
    expect(venueDisabledReason(items, "bybit")).toBeNull();
    expect(venueList(["binance", "okx"])).toBe("币安、OKX");
  });
});
